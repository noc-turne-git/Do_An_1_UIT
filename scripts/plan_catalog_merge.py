"""Build a no-write catalog merge report for the three development databases.

The report is intentionally only a plan. It never INSERTs, UPDATEs or DELETEs.
Photos follow the Bich Ngan value by policy; all other business-field conflicts
are reported for review. Embedding and timestamp fields are environment-local
and are excluded from conflicts.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Any

from sqlalchemy import create_engine, text


ROOT = Path(__file__).resolve().parents[1]
BACKEND_ENV = ROOT / "backend/.env"
REMOTE_ENV = ROOT / "backend/.env.embedding-remote.local"

SOURCE_FILES = {
    "docker_qwen": BACKEND_ENV,
    "bich_ngan": REMOTE_ENV,
    "thien_ngan": BACKEND_ENV,
}

# These fields are generated per environment or change during ordinary DB work.
# They must not block a catalog merge review. ``updated_at`` is still loaded
# and used as the row-level recency signal for business-field conflicts.
IGNORED_FIELDS = {
    "embedding",
    "embedding_model",
    "embedding_hash",
    "embedded_at",
    "created_at",
    "updated_at",
}

# The explicit merge policy requested for this report.
PHOTOS_FIELD = "photos"


def _line_value(pattern: str, content: str) -> str | None:
    match = re.search(pattern, content, re.MULTILINE)
    if not match:
        return None
    return match.group(1).strip().strip('"').strip("'")


def _psycopg_url(url: str) -> str:
    return re.sub(r"^postgresql://", "postgresql+psycopg://", url)


def _urls() -> dict[str, str | None]:
    backend = BACKEND_ENV.read_text(encoding="utf-8")
    remote = REMOTE_ENV.read_text(encoding="utf-8") if REMOTE_ENV.exists() else ""
    return {
        "docker_qwen": _line_value(r"^DATABASE_URL=(.+)$", backend),
        "bich_ngan": (_psycopg_url(value) if (value := _line_value(r"^DATABASE_URL=(.+)$", remote)) else None),
        "thien_ngan": (
            _psycopg_url(value)
            if (value := _line_value(r"^#DATABASE_URL=(.+)$", backend))
            else None
        ),
    }


def _safe_target(url: str | None) -> dict[str, Any] | None:
    if not url:
        return None
    from sqlalchemy.engine import make_url

    parsed = make_url(url)
    return {
        "scheme": parsed.drivername,
        "host": parsed.host,
        "port": parsed.port,
        "database": parsed.database,
    }


def _load_places(url: str) -> tuple[dict[str, dict[str, Any]], list[str]]:
    query = text(
        """
        SELECT to_jsonb(p) - ARRAY[
            'embedding', 'embedding_model', 'embedding_hash', 'embedded_at'
        ] AS row
        FROM public.places p
        ORDER BY place_id
        """
    )
    engine = create_engine(url, connect_args={"connect_timeout": 8}, pool_pre_ping=True)
    try:
        with engine.connect() as connection:
            rows = [dict(result["row"]) for result in connection.execute(query).mappings()]
            columns = sorted({key for row in rows for key in row})
    finally:
        engine.dispose()
    return {row["place_id"]: row for row in rows}, columns


def _value_for(row: dict[str, Any] | None, field: str) -> Any:
    if row is None:
        return None
    return row.get(field)


def _serialized(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)


def _timestamp(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def _resolve_field(field: str, rows: dict[str, dict[str, Any] | None]) -> tuple[Any, str | None, str | None, dict[str, Any] | None]:
    """Return (value, source, resolution, conflict_details)."""
    values = {source: _value_for(row, field) for source, row in rows.items() if row is not None}
    if len({_serialized(value) for value in values.values()}) <= 1:
        return next(iter(values.values()), None), None, None, None

    if field == PHOTOS_FIELD and rows.get("bich_ngan") is not None:
        return _value_for(rows["bich_ngan"], field), "bich_ngan", "photos_policy", None

    non_null = {source: value for source, value in values.items() if value is not None}
    if len({_serialized(value) for value in non_null.values()}) == 1:
        source = next(iter(non_null))
        return non_null[source], source, "fill_missing", None

    timestamps = {source: _timestamp(_value_for(row, "updated_at"))
                  for source, row in rows.items() if row is not None and source in non_null}
    usable = {source: stamp for source, stamp in timestamps.items() if stamp is not None}
    if not usable:
        return None, None, None, {"reason": "conflicting_values_without_updated_at",
                                  "values": values, "updated_at_by_source": timestamps}
    newest = max(usable.values())
    newest_sources = [source for source, stamp in usable.items() if stamp == newest]
    newest_values = {_serialized(non_null[source]) for source in newest_sources}
    if len(newest_sources) > 1 and len(newest_values) > 1:
        return None, None, None, {"reason": "same_latest_updated_at_with_conflicting_values",
                                  "values": values, "updated_at_by_source": timestamps}
    source = newest_sources[0]
    return non_null[source], source, "newest_updated_at", None


def _load_state() -> tuple[dict[str, str | None], dict[str, dict[str, dict[str, Any]]], dict[str, list[str]], dict[str, dict[str, str]]]:
    urls = _urls()
    loaded: dict[str, dict[str, dict[str, Any]]] = {}
    columns: dict[str, list[str]] = {}
    errors: dict[str, dict[str, str]] = {}

    for source, url in urls.items():
        if not url:
            errors[source] = {"type": "url_not_configured", "message": "DATABASE_URL was not found"}
            continue
        try:
            loaded[source], columns[source] = _load_places(url)
        except Exception as exc:  # noqa: BLE001 - report connection failures without writing.
            errors[source] = {"type": type(exc).__name__, "message": str(exc).splitlines()[0][:240]}
    return urls, loaded, columns, errors


def _resolve_catalog(loaded: dict[str, dict[str, dict[str, Any]]], columns: dict[str, list[str]]):
    source_names = [name for name in SOURCE_FILES if name in loaded]
    all_ids = sorted({place_id for rows in loaded.values() for place_id in rows})
    comparable_fields = sorted(
        set().union(*(set(columns.get(source, ())) for source in source_names))
        - IGNORED_FIELDS - {"place_id"}
    )
    merged: dict[str, dict[str, Any]] = {}
    unresolved: list[dict[str, Any]] = []
    counts: dict[str, int] = {}
    source_counts: dict[str, dict[str, int]] = {}
    for place_id in all_ids:
        rows = {source: loaded[source].get(place_id) for source in source_names}
        result = {"place_id": place_id}
        for field in comparable_fields:
            value, source, resolution, conflict = _resolve_field(field, rows)
            if conflict:
                names = {name: _value_for(row, "name") for name, row in rows.items() if row is not None}
                unresolved.append({"place_id": place_id, "name_by_source": names, "field": field, **conflict})
                continue
            result[field] = value
            if resolution:
                counts[resolution] = counts.get(resolution, 0) + 1
                field_sources = source_counts.setdefault(field, {})
                field_sources[source] = field_sources.get(source, 0) + 1
        merged[place_id] = result
    return merged, unresolved, counts, source_counts, all_ids


def build_report() -> dict[str, Any]:
    urls, loaded, columns, errors = _load_state()

    source_names = [name for name in SOURCE_FILES if name in loaded]
    all_ids = sorted({place_id for rows in loaded.values() for place_id in rows})
    merged, unresolved_conflicts, auto_resolution_counts, auto_resolution_sources, _ = _resolve_catalog(loaded, columns)

    # Photos have an explicit policy and never enter the manual conflict list.
    photo_decisions = 0
    for place_id in all_ids:
        rows = {source: loaded[source].get(place_id) for source in source_names}
        if rows.get("bich_ngan") is not None:
            if len({_serialized(_value_for(row, PHOTOS_FIELD)) for row in rows.values() if row is not None}) > 1:
                photo_decisions += 1

    id_presence = {
        source: {
            "row_count": len(loaded[source]),
            "only_in_source": sorted(set(loaded[source]) - set().union(*(set(loaded[other]) for other in source_names if other != source))),
        }
        for source in source_names
    }

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "mode": "dry_run_no_writes",
        "photos_policy": "bich_ngan_wins",
        "ignored_fields": sorted(IGNORED_FIELDS),
        "sources": {source: {"target": _safe_target(urls[source]), "status": "ok" if source in loaded else "error"}
                    for source in SOURCE_FILES},
        "errors": errors,
        "schema": {
            "same_columns_for_loaded_sources": len({tuple(columns[source]) for source in source_names}) <= 1,
            "columns_by_source": columns,
        },
        "id_presence": id_presence,
        "summary": {
            "union_place_ids": len(all_ids),
            "auto_resolved_field_count": sum(auto_resolution_counts.values()),
            "auto_resolution_counts": auto_resolution_counts,
            "auto_resolution_sources_by_field": auto_resolution_sources,
            "photos_decisions_using_bich_ngan": photo_decisions,
            "unresolved_conflict_field_count": len(unresolved_conflicts),
            "unresolved_conflict_place_count": len({item["place_id"] for item in unresolved_conflicts}),
            "photos_excluded_from_conflicts": True,
        },
        "unresolved_conflicts": unresolved_conflicts,
    }


def _backup_places(url: str, output: Path) -> None:
    query = text("SELECT to_jsonb(p) AS row FROM public.places p ORDER BY place_id")
    engine = create_engine(url, connect_args={"connect_timeout": 8}, pool_pre_ping=True)
    try:
        with engine.connect() as connection:
            rows = [result["row"] for result in connection.execute(query).mappings()]
        output.write_text(json.dumps(rows, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
    finally:
        engine.dispose()


def _apply_target(url: str, merged: dict[str, dict[str, Any]], fields: list[str]) -> int:
    write_fields = [field for field in fields if field not in IGNORED_FIELDS and field != "place_id"]
    quoted = lambda field: f'"{field}"'
    update_sql = text(
        f'''UPDATE public.places AS target
            SET {", ".join(f"{quoted(field)} = source.{quoted(field)}" for field in write_fields)}
            FROM jsonb_populate_record(NULL::public.places, CAST(:payload AS jsonb)) AS source
            WHERE target.place_id = source.place_id'''
    )
    insert_fields = ["place_id", *write_fields]
    insert_sql = text(
        f'''INSERT INTO public.places ({", ".join(quoted(field) for field in insert_fields)})
            SELECT {", ".join(f"source.{quoted(field)}" for field in insert_fields)}
            FROM jsonb_populate_record(NULL::public.places, CAST(:payload AS jsonb)) AS source
            ON CONFLICT (place_id) DO NOTHING'''
    )
    changed = 0
    engine = create_engine(url, connect_args={"connect_timeout": 8}, pool_pre_ping=True)
    try:
        with engine.begin() as connection:
            for row in merged.values():
                payload = json.dumps({field: row.get(field) for field in insert_fields}, ensure_ascii=False, default=str)
                result = connection.execute(update_sql, {"payload": payload})
                if result.rowcount == 0:
                    connection.execute(insert_sql, {"payload": payload})
                changed += 1
    finally:
        engine.dispose()
    return changed


def _validate_target(url: str, merged: dict[str, dict[str, Any]]) -> None:
    query = text("SELECT place_id, google_place_id FROM public.places WHERE google_place_id IS NOT NULL")
    engine = create_engine(url, connect_args={"connect_timeout": 8}, pool_pre_ping=True)
    try:
        with engine.connect() as connection:
            existing = {row["google_place_id"]: row["place_id"]
                        for row in connection.execute(query).mappings()}
    finally:
        engine.dispose()
    incoming: dict[str, str] = {}
    for place_id, row in merged.items():
        external_id = row.get("google_place_id")
        if not external_id:
            continue
        previous = incoming.setdefault(external_id, place_id)
        if previous != place_id:
            raise RuntimeError(f"Merged catalog has duplicate google_place_id {external_id}")
        owner = existing.get(external_id)
        if owner and owner != place_id:
            raise RuntimeError(f"Target already assigns google_place_id {external_id} to {owner}, not {place_id}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Write the JSON report to this path")
    parser.add_argument("--apply", action="store_true", help="Backup and apply the merge to all configured databases")
    parser.add_argument("--backup-dir", type=Path, default=Path("logs/catalog-merge-backup"))
    args = parser.parse_args()
    report = build_report()
    if args.apply:
        if report["summary"]["unresolved_conflict_field_count"]:
            raise SystemExit("Refusing to apply while unresolved conflicts remain")
        urls, loaded, columns, errors = _load_state()
        if errors or len(loaded) != len(SOURCE_FILES):
            raise SystemExit(f"Refusing to apply with unavailable sources: {errors}")
        merged, unresolved, _, _, all_ids = _resolve_catalog(loaded, columns)
        if unresolved:
            raise SystemExit("Refusing to apply while unresolved conflicts remain")
        backup_dir = args.backup_dir if args.backup_dir.is_absolute() else ROOT / args.backup_dir
        backup_dir.mkdir(parents=True, exist_ok=True)
        for source, url in urls.items():
            if url:
                _validate_target(url, merged)
        for source, url in urls.items():
            if url:
                _backup_places(url, backup_dir / f"{source}.json")
        fields = sorted(set().union(*(set(values) for values in columns.values())))
        applied = {}
        for source, url in urls.items():
            if url:
                applied[source] = _apply_target(url, merged, fields)
        report["mode"] = "applied_with_backups"
        report["apply"] = {"backup_dir": str(backup_dir), "rows_processed_per_source": applied,
                           "merged_place_ids": len(all_ids)}
    payload = json.dumps(report, ensure_ascii=False, indent=2, default=str)
    if args.output:
        output = args.output if args.output.is_absolute() else ROOT / args.output
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(payload + "\n", encoding="utf-8")
        print(output)
    else:
        print(payload)


if __name__ == "__main__":
    main()
