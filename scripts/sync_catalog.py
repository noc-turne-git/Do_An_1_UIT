"""Compare the local place catalog with Supabase, or copy from it on request.

The local database is the development catalog for Frontend, Backend and AI. Supabase
is only read, and nothing here runs automatically once the local catalog has rows.

check: compare schema, IDs and fields, and test the local encoder (read-only);
pull: add places that are missing locally. Existing rows are never changed unless
      --overwrite-local is given, which discards local edits after saving them to a file.
"""
import argparse
import asyncio
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
import json
from math import sqrt
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT)]

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError

from app.db.compatibility import compatibility_report

OUTPUT = ROOT / "logs/catalog-sync"
VECTOR_FIELDS = ("embedding", "embedding_model", "embedding_hash", "embedded_at")
# Each database owns its own vectors. updated_at is compared because Agent C cites it as price evidence.
IGNORED_FIELDS = set(VECTOR_FIELDS)


def source_engine():
    from scripts.agent_b_qwen_local import remote_settings

    url = make_url(remote_settings().database_url.get_secret_value()).set(drivername="postgresql+psycopg")
    if url.host == "127.0.0.1" and url.port == 55437:
        raise RuntimeError("Source and target must be different")
    return create_engine(url, connect_args={"connect_timeout": 10})


def read_only(connection):
    # Poolers drop startup options, so the mode is set and checked per transaction.
    connection.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
    if connection.execute(text("SHOW transaction_read_only")).scalar_one() != "on":
        raise RuntimeError("Expected a read-only transaction")
    connection.execute(text("SET LOCAL statement_timeout = '60s'"))


@contextmanager
def source_timestamps(connection):
    """Write places without the trigger that would replace the Supabase updated_at.

    The trigger change is part of the caller's transaction, so a rollback restores it.
    """
    connection.execute(text("ALTER TABLE public.places DISABLE TRIGGER places_updated"))
    yield
    connection.execute(text("ALTER TABLE public.places ENABLE TRIGGER places_updated"))


def read_catalog(connection):
    """Return {place_id: row}, without vectors. Timestamps are rendered in UTC."""
    connection.execute(text("SET LOCAL TIME ZONE 'UTC'"))
    rows = connection.execute(text("""
        SELECT to_jsonb(p) - CAST(:vectors AS text[]) FROM public.places p ORDER BY place_id
    """), {"vectors": list(VECTOR_FIELDS)}).scalars().all()
    return {row["place_id"]: row for row in rows}


def read_source():
    engine = source_engine()
    try:
        with engine.connect() as connection:
            read_only(connection)
            return read_catalog(connection)
    finally:
        engine.dispose()


def fingerprint(rows):
    content = [{key: value for key, value in row.items() if key not in IGNORED_FIELDS} for row in rows.values()]
    return sha256(json.dumps(content, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def compare(source, target):
    """List missing, extra and changed rows. A column absent on one side counts as a change."""
    changed = {}
    for key in source.keys() & target.keys():
        before, after = target[key], source[key]
        fields = sorted(field for field in (before.keys() | after.keys()) - IGNORED_FIELDS
                        if field not in before or field not in after or before[field] != after[field])
        if fields:
            changed[key] = fields
    return {"source_rows": len(source), "target_rows": len(target),
            "missing": sorted(source.keys() - target.keys()), "extra": sorted(target.keys() - source.keys()),
            "changed": changed, "changed_fields": dict(Counter(f for fields in changed.values() for f in fields)),
            "source_sha256": fingerprint(source), "target_sha256": fingerprint(target)}


def in_sync(difference):
    return not (difference["missing"] or difference["extra"] or difference["changed"])


def summary(difference):
    return {**{key: difference[key] for key in ("source_rows", "target_rows", "changed_fields")},
            "missing": len(difference["missing"]), "extra": len(difference["extra"]),
            "changed": len(difference["changed"]), "in_sync": in_sync(difference),
            "identical_fingerprint": difference["source_sha256"] == difference["target_sha256"]}


def copy_rows(engine, source, *, overwrite_local=False, output=OUTPUT):
    """Add missing source rows in one transaction. Local rows change only when asked to."""
    from scripts.agent_b_qwen_local import guard_target

    guard_target(engine.url)
    with engine.begin() as connection:
        connection.execute(text("LOCK TABLE public.places IN SHARE ROW EXCLUSIVE MODE"))
        columns = set(connection.execute(text("""SELECT column_name FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = 'places'""")).scalars())
        incoming = set().union(*(row.keys() for row in source.values()))
        if incoming - columns:
            raise RuntimeError(f"Local schema lacks source columns: {sorted(incoming - columns)}")
        target = read_catalog(connection)
        difference = compare(source, target)
        replaced = difference["changed"] if overwrite_local else {}
        keys = sorted([*difference["missing"], *replaced])
        if not keys:
            return difference
        output.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        (output / f"{stamp}-before.json").write_text(json.dumps({
            "inserted": difference["missing"], "changed_fields": replaced,
            "previous_rows": [target[key] for key in replaced],
        }, ensure_ascii=False, indent=1), encoding="utf-8")
        names = sorted(incoming)
        assignments = ", ".join(f"{name} = EXCLUDED.{name}" for name in names if name != "place_id")
        # PostgreSQL converts JSON values using the column types.
        statement = text(f"""INSERT INTO public.places ({", ".join(names)}) SELECT {", ".join(names)}
            FROM jsonb_populate_record(NULL::public.places, CAST(:row AS jsonb))
            ON CONFLICT (place_id) DO UPDATE SET {assignments}""")
        with source_timestamps(connection):
            connection.execute(statement, [{"row": json.dumps(source[key], ensure_ascii=False)} for key in keys])
        remaining = compare(source, read_catalog(connection))
        if remaining["missing"] or remaining["changed"].keys() != difference["changed"].keys() - replaced.keys():
            raise RuntimeError("Copied rows differ from the source; rolled back")
    return difference


async def probe_encoder(engine, settings, *, samples=2):
    """Re-embed stored documents. Matching vectors must point the same way as the stored ones.

    Equal model names or dimensions do not prove that two encoders share a vector space.
    """
    from ai.agents.recommendation.embeddings import embed_texts, embedding_client
    from app.repositories.place_catalog import _compatible_models
    from scripts.embed_places import place_text
    from shared.errors import ApplicationError

    with engine.connect() as connection:
        read_only(connection)
        rows = [row for row in connection.execute(text("""
            SELECT place_id, name, types, primary_taxonomy, taxonomy_tags, address, description,
                   embedding::text AS vector, embedding_hash
            FROM public.places WHERE embedding IS NOT NULL AND embedding_model = ANY(CAST(:models AS text[]))
            ORDER BY md5(place_id)
        """), {"models": _compatible_models(settings.place_embedding_model)}).mappings()
            if row["embedding_hash"] == sha256(place_text(row).encode()).hexdigest()][:samples]
    result = {"model": settings.place_embedding_model, "samples": len(rows)}
    if not rows:
        return {**result, "ok": False, "error": "no_stored_vector_for_model"}
    try:
        async with embedding_client(settings.model_copy(update={"disable_execution_timeouts": False})) as client:
            vectors = await embed_texts(client, settings, [place_text(row) for row in rows])
    except ApplicationError as exc:
        return {**result, "ok": False, "error": f"{exc.code}: {exc.message}"}

    def cosine(a, b):
        return sum(x * y for x, y in zip(a, b, strict=True)) / sqrt(sum(x * x for x in a) * sum(y * y for y in b))

    lowest = min(cosine(json.loads(row["vector"]), vector) for row, vector in zip(rows, vectors, strict=True))
    return {**result, "ok": lowest >= 0.99, "lowest_cosine": round(lowest, 5)}


def check():
    from scripts.agent_b_qwen_local import target_engine, trial_settings

    settings, target = trial_settings(), target_engine()
    try:
        with target.connect() as connection:
            read_only(connection)
            local = read_catalog(connection)
            report = {"local": compatibility_report(connection, settings.place_embedding_model)}
        report["encoder_probe"] = asyncio.run(probe_encoder(target, settings))
    finally:
        target.dispose()
    report["ok"] = report["local"]["ok"] and report["encoder_probe"]["ok"]
    try:
        # Informational: local improvements are expected to differ from Supabase.
        report["compared_with_supabase"] = summary(compare(read_source(), local))
    except (OperationalError, RuntimeError) as exc:
        report["compared_with_supabase"] = f"unavailable: {type(exc).__name__}"
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=["check", "pull"])
    parser.add_argument("--overwrite-local", action="store_true", help="pull: replace edited local rows too")
    args = parser.parse_args()
    if args.action == "pull":
        from scripts.agent_b_qwen_local import prepare, preparation_lock, target_engine

        with preparation_lock():
            target = target_engine()
            try:
                difference = copy_rows(target, read_source(), overwrite_local=args.overwrite_local)
            finally:
                target.dispose()
            kept = 0 if args.overwrite_local else len(difference["changed"])
            print(f"Added {len(difference['missing'])} places; kept {kept} local versions that differ from Supabase.")
            asyncio.run(prepare(10))
    report = check()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    raise SystemExit(0 if report["ok"] else 1)


if __name__ == "__main__":
    main()
