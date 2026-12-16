"""Back up, publish and verify the final Agent C price snapshot on Supabase."""

import argparse
import csv
import hashlib
import io
import json
import os
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit

import psycopg
from dotenv import dotenv_values
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from update_place_prices import ROOT, integer, valid_price


NAMESPACE = "agent_c_budget"
EXPECTED_STATUS = {
    "VERIFIED_PRICE": 21, "VERIFIED_FREE": 63, "DOCUMENTED_PRICE": 103,
    "ESTIMATED": 444, "ESTIMATED_FREE": 267, "UNKNOWN": 2,
}
EXPECTED_COHORTS = {"DIRECT_189": 189, "CONDITIONAL_33": 33, "FOLLOWUP_678": 678}
UNITS = {
    "VND_FREE", "VND_PER_PERSON_VISIT", "VND_PER_PERSON_MEAL", "VND_PER_PERSON_DRINK",
    "VND_PER_PERSON_TOUR", "VND_PER_PERSON_MONUMENT", "VND_PER_PERSON_ROUND_TRIP",
    "VND_PER_PERSON_SNACK", "VND_PER_PERSON_BOAT_TRIP",
}
RULE_FIELDS = {
    "conditional_rates": ("conditional_rates_json", list),
    "calculation": ("calculation_json", dict),
    "normalized_conditions": ("normalized_conditions_json", list),
    "normalized_source_urls": ("normalized_source_urls_json", list),
    "review_source_urls": ("source_urls_for_review_json", list),
    "same_place_sample_conditions": ("same_place_sample_conditions_json", list),
}


def required(row, field):
    value = row[field].strip()
    if not value:
        raise ValueError(f"missing {field}")
    return value


def json_field(row, field, kind):
    value = json.loads(row[field])
    if not isinstance(value, kind):
        raise ValueError(f"invalid {field}")
    return value


def amount(row, field):
    return integer(row[field]) if row[field] else None


def budget_payload(row, source_hash):
    lo, hi = (amount(row, f"budget_{bound}_vnd") for bound in ("min", "max"))
    status, unit = row["budget_price_status"], row["budget_unit"]
    confidence = row["budget_confidence"]
    service = required(row, "budget_service")
    conditions = required(row, "budget_conditions")
    if row["normalized_currency"] != "VND" or status not in EXPECTED_STATUS:
        raise ValueError("invalid currency or price status")
    if (lo, hi, service) != (
        amount(row, "normalized_min_vnd"), amount(row, "normalized_max_vnd"), row["normalized_scope"],
    ):
        raise ValueError("normalized bounds or scope differ from final budget data")
    if status == "UNKNOWN":
        if (lo, hi, unit, confidence) != (None, None, "UNIT_UNKNOWN", "NONE"):
            raise ValueError("UNKNOWN requires null bounds and unknown unit")
    else:
        if lo is None or hi is None or not 0 <= lo <= hi or unit not in UNITS:
            raise ValueError("invalid budget range or unit")
        if confidence not in {"HIGH", "MEDIUM", "LOW"}:
            raise ValueError("invalid confidence for known price")
        if status in {"ESTIMATED_FREE", "VERIFIED_FREE"}:
            if (lo, hi) != (0, 0) or service == "availability_or_identity_unresolved":
                raise ValueError("free price requires zero bounds and a resolved service")
        elif hi == 0 or (lo == 0 and status != "ESTIMATED"):
            raise ValueError("invalid non-free price")
    requires_conditions = required(row, "budget_requires_conditions")
    if requires_conditions not in {"YES", "NO"}:
        raise ValueError("invalid conditions flag")
    source_urls = json_field(row, "budget_source_urls_json", list)
    if any(not isinstance(url, str) or urlsplit(url).scheme not in {"http", "https"}
           or not urlsplit(url).hostname for url in source_urls):
        raise ValueError("invalid budget source URL")
    if status.startswith("VERIFIED_") and not source_urls:
        raise ValueError("verified price requires sources")
    ids = row["budget_reference_ids"].split(" | ") if row["budget_reference_ids"] else []
    places = row["budget_reference_places"].split(" | ") if row["budget_reference_places"] else []
    return {
        "schema_version": 1,
        "dataset_sha256": source_hash,
        "normalization_version": required(row, "normalization_version"),
        "snapshot_as_of": required(row, "snapshot_as_of"),
        "audit_cohort": required(row, "budget_audit_cohort"),
        "default_rate": {
            "min_vnd": lo, "max_vnd": hi, "currency": "VND", "unit": unit,
            "service_scope": service, "price_status": status, "confidence": confidence,
            "evidence_type": required(row, "budget_evidence_type"), "source_urls": source_urls,
            "references": [{"id": key, "place": name} for key, name in zip(ids, places, strict=True)],
            "reason": required(row, "budget_reason"),
            "conditions": conditions, "requires_conditions": requires_conditions == "YES",
            "shared_cost_key": row["budget_shared_cost_key"] or None,
            "catalog_warning": row["budget_catalog_warning"] or None,
        },
        "resolution": {
            "route": required(row, "agent_c_price_route"),
            "llm_estimation_policy": required(row, "llm_estimation_policy"),
            "shared_cost_key_candidate": row["shared_cost_key_candidate"] or None,
            "reported_scope": row["phase2_reported_scope"] or None,
            "target_unit": required(row, "target_unit"),
            "note": required(row, "agent_c_price_note"),
            **{key: json_field(row, field, kind) for key, (field, kind) in RULE_FIELDS.items()},
        },
    }


def load_csv(path):
    data = path.read_bytes()
    source_hash = hashlib.sha256(data).hexdigest()
    rows = {}
    with io.StringIO(data.decode("utf-8-sig"), newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        if not reader.fieldnames or len(reader.fieldnames) != len(set(reader.fieldnames)):
            raise ValueError("missing or duplicate CSV headers")
        for row in reader:
            try:
                key = required(row, "place_id")
                if key in rows or key != row["Place ID"] or None in row or None in row.values():
                    raise ValueError("duplicate place_id, inconsistent identity or malformed row")
                rows[key] = (row, budget_payload(row, source_hash))
            except (AttributeError, KeyError, ValueError) as exc:
                raise ValueError(f"CSV line {reader.line_num}: {exc}") from None
    if len(rows) != 900 or Counter(row["budget_price_status"] for row, _ in rows.values()) != EXPECTED_STATUS:
        raise ValueError("unexpected CSV count or status distribution")
    if Counter(row["budget_audit_cohort"] for row, _ in rows.values()) != EXPECTED_COHORTS:
        raise ValueError("unexpected price audit cohorts")
    versions = {(payload["normalization_version"], payload["snapshot_as_of"]) for _, payload in rows.values()}
    if len(versions) != 1:
        raise ValueError("inconsistent price snapshot version")
    return rows, source_hash


def connect(project_ref):
    backend = dotenv_values(ROOT / "backend/.env")
    database_url = os.environ.get("DATABASE_URL") or backend.get("DATABASE_URL")
    api_url = os.environ.get("SUPABASE_URL") or backend.get("SUPABASE_URL")
    if not database_url or not api_url or urlsplit(api_url).hostname != f"{project_ref}.supabase.co":
        raise ValueError("configured Supabase API URL does not match --project-ref")
    target = urlsplit(database_url)
    host = target.hostname or ""
    if not (host == f"db.{project_ref}.supabase.co" or (
        host.endswith(".pooler.supabase.com") and (target.username or "").endswith(f".{project_ref}")
    )):
        raise ValueError("configured PostgreSQL URL does not match --project-ref")
    url = database_url.replace("postgresql+psycopg://", "postgresql://", 1)
    connection = psycopg.connect(url, connect_timeout=10, sslmode="require", autocommit=True, row_factory=dict_row)
    if not connection.pgconn.ssl_in_use:
        connection.close()
        raise ValueError("PostgreSQL connection is missing TLS")
    return connection


def begin(connection, *, write=False):
    connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"
                       if not write else "SET TRANSACTION READ WRITE")
    connection.execute("SET LOCAL lock_timeout = '5s'")
    connection.execute("SET LOCAL statement_timeout = '30s'")
    connection.execute("SET LOCAL TimeZone = 'UTC'")
    if write:
        connection.execute("LOCK TABLE public.places IN SHARE ROW EXCLUSIVE MODE")


def schema(connection):
    return connection.execute("""
        SELECT current_database() AS database, current_user AS role,
           (SELECT jsonb_object_agg(column_name, data_type) FROM information_schema.columns
               WHERE table_schema = 'public' AND table_name = 'places') AS columns,
           (SELECT jsonb_object_agg(conname, pg_get_constraintdef(oid)) FROM pg_constraint
               WHERE conrelid = 'public.places'::regclass) AS constraints,
           (SELECT jsonb_agg(enumlabel::text ORDER BY enumsortorder) FROM pg_enum
               WHERE enumtypid = 'public.price_status'::regtype) AS legacy_status_enum,
           (SELECT jsonb_object_agg(tgname, jsonb_build_object('enabled', tgenabled::text,
                        'definition', pg_get_triggerdef(oid), 'function', pg_get_functiondef(tgfoid)))
               FROM pg_trigger WHERE tgrelid = 'public.places'::regclass AND NOT tgisinternal) AS triggers
    """).fetchone()


def snapshot(connection):
    query = """
        SELECT place_id, name, area_id, address, primary_taxonomy, category, price,
               sha256(convert_to((to_jsonb(p) - 'price')::text, 'UTF8')) AS non_price_hash
        FROM public.places AS p ORDER BY place_id
    """
    result = {}
    for row in connection.execute(query):
        row["non_price_hash"] = bytes(row["non_price_hash"]).hex()
        result[row.pop("place_id")] = row
    return result


def plan(rows, before):
    missing = sorted(rows.keys() - before.keys())
    extra = sorted(before.keys() - rows.keys())
    errors, after = [], {}
    for key in rows.keys() & before.keys():
        row, payload = rows[key]
        live = before[key]
        price = live["price"]
        identities = {
            "name": row["Tên địa điểm"], "area_id": row["area_id"], "address": row["address_db"] or None,
            "primary_taxonomy": row["primary_taxonomy"], "category": row["category_db"] or None,
        }
        if any(live[field] != value for field, value in identities.items()):
            errors.append([key, "catalog identity differs from the CSV"])
            continue
        if not isinstance(price, dict) or not valid_price(price) or (
            price.get("min"), price.get("max"), price.get("currency"), price.get("price_status")
        ) != (amount(row, "price_min_vnd"), amount(row, "price_max_vnd"), row["currency_db"], row["price_status_db"]):
            errors.append([key, "legacy price differs from the CSV baseline"])
            continue
        if payload["audit_cohort"] == "DIRECT_189" and (
            payload["default_rate"]["min_vnd"], payload["default_rate"]["max_vnd"]
        ) != (price["min"], price["max"]):
            errors.append([key, "direct rate changes the established price bounds"])
            continue
        if NAMESPACE in price and price[NAMESPACE] != payload:
            errors.append([key, "another Agent C price payload already exists"])
            continue
        after[key] = live | {"price": price | {NAMESPACE: payload}}
    changes = sum(after[key] != before[key] for key in after)
    return after, {
        "catalog_count": len(before), "matched": len(rows.keys() & before.keys()), "update": changes,
        "unchanged": len(after) - changes, "error": len(errors), "errors": sorted(errors),
        "missing": missing, "extra": extra,
        "legacy_status_before": dict(Counter(row["price"]["price_status"] for row in before.values()
                                            if isinstance(row["price"], dict) and "price_status" in row["price"])),
        "budget_status_before": budget_counts(before), "budget_status_after": budget_counts(after),
    }


def budget_counts(snapshot_rows):
    return dict(Counter((row["price"] or {}).get(NAMESPACE, {}).get("default_rate", {}).get("price_status", "ABSENT")
                        for row in snapshot_rows.values()))


def verify(expected, actual):
    if expected.keys() != actual.keys():
        raise ValueError("catalog count or place IDs changed")
    differences = sorted(key for key in expected if expected[key] != actual[key])
    if differences:
        raise ValueError(f"{len(differences)} places diverged from the expected snapshot, first ID: {differences[0]}")


def write_json(path, value):
    # Exclusive creation prevents overwriting a backup or audit trail on retry.
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())


def replace_prices(connection, before, after, before_schema):
    changes = [
        {"place_id": key, "old_price": row["price"], "new_price": after[key]["price"]}
        for key, row in before.items() if row["price"] != after[key]["price"]
    ]
    if not changes:
        return 0
    trigger = (before_schema["triggers"] or {}).get("places_updated", {})
    if trigger.get("enabled") != "O" or "NEW.updated_at = now(); RETURN NEW;" not in trigger.get("function", ""):
        raise ValueError("unexpected places_updated trigger; cannot preserve updated_at safely")
    # This trigger only touches updated_at. Keep it and its original state on commit.
    # All other triggers and validation run as usual. An error rolls back both DDL and DML.
    connection.execute("ALTER TABLE public.places DISABLE TRIGGER places_updated")
    result = connection.execute("""
        UPDATE public.places AS places SET price = changes.new_price
        FROM jsonb_to_recordset(%s) AS changes(place_id text, old_price jsonb, new_price jsonb)
        WHERE places.place_id = changes.place_id AND places.price IS NOT DISTINCT FROM changes.old_price
    """, (Jsonb(changes),))
    if result.rowcount != len(changes):
        raise ValueError("price update did not match the backed-up rows")
    connection.execute("ALTER TABLE public.places ENABLE TRIGGER places_updated")
    connection.execute("SET CONSTRAINTS ALL IMMEDIATE")
    return result.rowcount


def run(args):
    folder = args.artifacts
    folder.mkdir(parents=True, exist_ok=True)
    backup_path = folder / "backup.json"
    if args.mode == "dry-run":
        rows, source_hash = load_csv(args.csv)
        with connect(args.project_ref) as connection, connection.transaction():
            begin(connection)
            live_schema, live = schema(connection), snapshot(connection)
        write_json(backup_path, {"project_ref": args.project_ref, "source_sha256": source_hash,
                                 "schema": live_schema, "places": live})
        _, stats = plan(rows, live)
        write_json(folder / "dry-run.json", stats)
        print(json.dumps(stats))
        if stats["error"] or stats["missing"] or stats["extra"]:
            raise ValueError("dry-run found conflicts; resolve them before apply")
        return

    backup = json.loads(backup_path.read_text(encoding="utf-8"))
    if backup["project_ref"] != args.project_ref:
        raise ValueError("backup belongs to a different Supabase project")
    rows, source_hash = load_csv(args.csv)
    if backup["source_sha256"] != source_hash:
        raise ValueError("CSV differs from the backed-up dataset")
    expected, stats = plan(rows, backup["places"])
    if stats != json.loads((folder / "dry-run.json").read_text(encoding="utf-8")) or (
        stats["error"] or stats["missing"] or stats["extra"]
    ):
        raise ValueError("a matching successful dry-run is required")
    rollback = args.mode == "rollback"
    with connect(args.project_ref) as connection, connection.transaction():
        begin(connection, write=args.mode != "verify")
        live_schema, live = schema(connection), snapshot(connection)
        if live_schema != backup["schema"]:
            raise ValueError("live schema differs from backup")
        if args.mode != "verify":
            if rollback:
                # Allow unrelated catalog edits since apply, but guard every price against drift.
                if live.keys() != expected.keys() or any(
                    live[key]["price"] not in (expected[key]["price"], backup["places"][key]["price"])
                    for key in live
                ):
                    raise ValueError("catalog or price drift prevents automatic rollback")
                target = {key: record | {"price": backup["places"][key]["price"]} for key, record in live.items()}
            else:
                if live != expected:
                    verify(backup["places"], live)
                target = expected
            updated = replace_prices(connection, live, target, live_schema)
            verify(target, snapshot(connection))
            if live_schema != schema(connection):
                raise ValueError("price transaction altered the schema")
        else:
            target = expected
            verify(target, live)

    # Read committed data through a fresh PostgreSQL connection.
    if args.mode != "verify":
        with connect(args.project_ref) as connection, connection.transaction():
            begin(connection)
            actual, actual_schema = snapshot(connection), schema(connection)
        verify(target, actual)
        if actual_schema != backup["schema"]:
            raise ValueError("committed schema differs from backup")
    else:
        actual, updated = live, None

    status_counts = budget_counts(actual)
    examples = {}
    for key, record in actual.items():
        payload = record["price"].get(NAMESPACE)
        if payload:
            examples.setdefault(payload["default_rate"]["price_status"], {
                "place_id": key, "name": record["name"], "default_rate": payload["default_rate"],
            })
    result = {
        "project_ref": args.project_ref, "source_sha256": source_hash, "mode": args.mode,
        "updated": updated, "verified_rows": len(actual), "legacy_and_non_price_fields_verified": True,
        "schema_verified": True, "budget_status": status_counts, "examples": examples,
    }
    write_json(folder / f"{args.mode}-verified.json", result)
    print(json.dumps({key: value for key, value in result.items() if key != "examples"}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("dry-run", "apply", "verify", "rollback"))
    parser.add_argument("--project-ref", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--csv", type=Path, default=ROOT / "agent_results/agent_c_price_final_900.csv")
    args = parser.parse_args()
    if not args.csv.is_file():
        parser.error("final price CSV is missing")
    if args.mode != "dry-run" and (args.artifacts / f"{args.mode}-verified.json").exists():
        parser.error("verification output already exists in this run directory")
    try:
        run(args)
    except psycopg.Error as exc:
        # Connection errors may contain connection details. Keep output limited to the error class and SQLSTATE.
        parser.exit(1, f"{type(exc).__name__} (SQLSTATE {exc.sqlstate or 'unavailable'})\n")
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
