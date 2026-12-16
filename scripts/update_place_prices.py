"""Audit and apply the reviewed 900-place price mapping with PostgreSQL."""

import argparse
import csv
import hashlib
import json
import os
import re
from collections import Counter
from decimal import Decimal, InvalidOperation
from pathlib import Path

import psycopg
from dotenv import dotenv_values
from psycopg.rows import dict_row


ROOT = Path(__file__).resolve().parents[1]
FIELDS = (
    "place_id name area_id primary_taxonomy old_min old_max new_min new_max currency "
    "price_status action method review_group scope unit ref_min ref_max ref_samples "
    "ref_sources sample_ids source_urls reason"
).split()
METHODS = Counter(DIRECT_A=20, REFERENCE_AREA=31, REFERENCE_NATIONAL=160)
STATUS = {"ESTIMATED", "UNKNOWN", "VERIFIED_FREE"}
PUBLISHED_PRICE_KEY = "agent_c_budget"


def integer(value):
    if not re.fullmatch(r"[0-9]+", value) or int(value) > (2**63 - 1):
        raise ValueError("invalid nonnegative bigint")
    return int(value)


def read_rows(path):
    rows = {}
    with path.open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source, strict=True)
        if reader.fieldnames != FIELDS:
            raise ValueError(f"{path.name}: invalid columns")
        for row in reader:
            try:
                for key in FIELDS:
                    if key in {"review_group", "ref_min", "ref_max"}:
                        if row[key] is None:
                            raise ValueError("missing field")
                    elif not row[key] or not row[key].strip():
                        raise ValueError(f"empty {key}")
                if None in row or row["place_id"] in rows:
                    raise ValueError("extra fields or duplicate place_id")
                for prefix in ("old", "new"):
                    lo, hi = (integer(row[f"{prefix}_{key}"]) for key in ("min", "max"))
                    if lo > hi:
                        raise ValueError("inverted price interval")
                if row["currency"] != "VND" or row["price_status"] not in STATUS:
                    raise ValueError("invalid currency or status")
                if row["action"] not in {"KEEP", "UPDATE_CONDITIONAL"}:
                    raise ValueError("unknown action")
                if (row["old_min"], row["old_max"]) == (row["new_min"], row["new_max"]):
                    if row["action"] != "KEEP":
                        raise ValueError("change action with equal bounds")
                elif row["action"] == "KEEP":
                    raise ValueError("KEEP with changed bounds")
                if row["ref_min"] or row["ref_max"]:
                    lo, hi = Decimal(row["ref_min"]), Decimal(row["ref_max"])
                    if not lo.is_finite() or not hi.is_finite() or not 0 <= lo <= hi:
                        raise ValueError("invalid reference interval")
                elif row["action"] != "KEEP":
                    raise ValueError("missing reference interval")
                if min(integer(row["ref_samples"]), integer(row["ref_sources"])) == 0:
                    raise ValueError("missing provenance counts")
                if any(not url.strip().startswith(("https://", "http://"))
                       for url in row["source_urls"].split(";") if url.strip()):
                    raise ValueError("invalid source URL")
            except (ValueError, InvalidOperation) as exc:
                raise ValueError(f"{path.name}, line {reader.line_num}: {exc}") from None
            rows[row["place_id"]] = row
    return rows


def load_mapping(mapping, changes, review_path):
    rows, changed = read_rows(mapping), read_rows(changes)
    expected = {key: row for key, row in rows.items() if row["action"] == "UPDATE_CONDITIONAL"}
    if len(rows) != 900 or len(changed) != 211 or changed != expected:
        raise ValueError("expected 900 rows and 211 identical change rows in both inputs")
    if Counter(row["method"] for row in changed.values()) != METHODS:
        raise ValueError("unexpected distribution of proposed update methods")
    review = json.loads(review_path.read_text(encoding="utf-8"))
    for label, path in (("mapping", mapping), ("changes", changes)):
        if hashlib.sha256(path.read_bytes()).hexdigest() != review["sha256"][label]:
            raise ValueError(f"{label} input differs from the reviewed CSV")
    approved = review["approved"]
    if approved.keys() - changed.keys():
        raise ValueError("review approves an ID outside the proposed changes")
    for key, source in approved.items():
        row = changed[key]
        if row["unit"] != "person_visit" or not source.startswith("https://"):
            raise ValueError(f"{key}: approval must document a basic per-person visit")
        if row["new_min"] == "0" and (row["new_max"] != "0" or row["method"] != "DIRECT_A"):
            raise ValueError(f"{key}: zero price requires direct evidence of free entry")
        if row["new_min"] != "0" and row["price_status"] != "ESTIMATED":
            raise ValueError(f"{key}: positive price must have ESTIMATED status")
    return rows, approved, review["excluded"]


def exclusion_reason(row, excluded):
    place_id = row["place_id"]
    if place_id in excluded:
        return excluded[place_id]
    if row["new_min"] == "0" and row["new_max"] != "0":
        return "ESTIMATED yêu cầu min dương. Khoảng 0–giá dương sai contract."
    if row["new_min"] == "0":
        return "Chưa xác nhận miễn phí cho toàn bộ phạm vi chi phí của bản ghi."
    if row["unit"] == "dish_or_portion":
        return "Mẫu tính theo món/phần. Catalog chưa xác định price là giá món hay ngân sách cả bữa/người."
    if row["unit"] == "person_tour":
        return "Tour đảo theo người không tương đương chuyến thuyền sông Hoài, vốn có thể tính theo thuyền/lượt."
    return {
        "beach": "Vé cửa bãi biển không bao quát được phạm vi giá cũ, có thể gồm dịch vụ hoặc vận chuyển.",
        "theme_park_entertainment": "Vé cửa tham chiếu chưa chứng minh tương đương gói vui chơi, show hoặc vận chuyển.",
        "nature_scenery": "Vé vào điểm chưa chứng minh tương đương chi phí tuyến trải nghiệm hoặc vận chuyển.",
        "photo_spot": "Chưa chứng minh có vé riêng cùng phạm vi với giá cũ và tách được dịch vụ tùy chọn.",
        "temple_religious": "Mẫu vé tham quan chưa chứng minh cùng phạm vi với giá gồm lựa chọn cáp treo.",
    }.get(row["primary_taxonomy"],
          "Chưa có bằng chứng về vé cơ bản của đúng bản ghi, tách khỏi vé tuyến, gói hoặc dịch vụ.")


def parse_price(raw):
    return json.loads(raw, parse_float=Decimal) if raw is not None else None


def valid_price(price):
    if price is None:
        return True
    if not isinstance(price, dict) or price.get("currency") != "VND":
        return False
    lo, hi, status = (price.get(key) for key in ("min", "max", "price_status"))
    if status == "UNKNOWN":
        return lo is None and hi is None
    if type(lo) is not int or type(hi) is not int:
        return False
    if status == "VERIFIED_FREE":
        return lo == hi == 0
    return status == "ESTIMATED" and 0 < lo <= hi <= (2**63 - 1)


def snapshot(connection):
    records = connection.execute("""
        SELECT place_id, name, area_id, primary_taxonomy, price::text AS price,
               updated_at, md5((to_jsonb(p) - 'price' - 'updated_at')::text) AS other_fields
        FROM public.places AS p ORDER BY place_id
    """)
    return {row["place_id"]: row for row in records}


def audit(rows, approved, excluded, live):
    results, updates = [], {}
    for key, row in rows.items():
        record = live.get(key)
        current = parse_price(record["price"]) if record else None
        patch = None
        if key in approved:
            lo, hi = int(row["new_min"]), int(row["new_max"])
            patch = {
                "min": lo, "max": hi, "currency": "VND",
                "price_status": "VERIFIED_FREE" if lo == hi == 0 else row["price_status"],
            }
        if record is None:
            status, reason = "CONFLICT", "Không tìm thấy place_id trên Supabase."
        elif any(record[field] != row[field] for field in ("name", "area_id", "primary_taxonomy")):
            status, reason = "CONFLICT", "Tên, khu vực hoặc taxonomy khác dữ liệu mapping của place_id."
        elif not isinstance(current, dict) or not valid_price(current):
            status, reason = "CONFLICT", "Giá hiện tại thiếu hoặc sai contract."
        elif patch and all(current.get(field) == value for field, value in patch.items()):
            status, reason = "UNCHANGED", "Giá hiện tại trùng đích đã duyệt."
        elif (current.get("min"), current.get("max"), current.get("currency"), current.get("price_status")) != (
            int(row["old_min"]), int(row["old_max"]), row["currency"], row["price_status"]
        ):
            status, reason = "CONFLICT", "Giá hoặc trạng thái hiện tại khác mốc giá cũ trong mapping."
        elif row["action"] == "KEEP":
            status, reason = "UNCHANGED", "KEEP và giá hiện tại khớp mapping."
        elif patch:
            updates[key] = {"price_before": record["price"], "patch": patch}
            status, reason = "SKIPPED", "Đủ điều kiện. Chờ apply."
        else:
            status, reason = "SKIPPED", exclusion_reason(row, excluded)
        results.append({
            **row, "status": status, "eligible": key in updates, "audit_reason": reason,
            "scope_evidence": approved.get(key, ""),
            "effective_new_status": patch["price_status"] if patch else "",
            "db_min": current.get("min") if isinstance(current, dict) else None,
            "db_max": current.get("max") if isinstance(current, dict) else None,
            "db_status": current.get("price_status") if isinstance(current, dict) else None,
            "db_currency": current.get("currency") if isinstance(current, dict) else None,
            "final_min": current.get("min") if isinstance(current, dict) else None,
            "final_max": current.get("max") if isinstance(current, dict) else None,
            "final_status": current.get("price_status") if isinstance(current, dict) else None,
        })
    return results, updates


def verify(before, after, expected, allow_updated_at):
    if before.keys() != after.keys():
        raise ValueError("catalog count or identities changed")
    for key, record in before.items():
        current = after[key]
        price = parse_price(current["price"])
        if not valid_price(price) or price != expected.get(key, parse_price(record["price"])):
            raise ValueError(f"{key}: unexpected or invalid final price")
        if current["other_fields"] != record["other_fields"]:
            raise ValueError(f"{key}: unexpected change outside price and updated_at")
        if current["updated_at"] != record["updated_at"] and not (allow_updated_at and key in expected):
            raise ValueError(f"{key}: unexpected updated_at change")


def diff(connection, before, updates, *, reverse=False):
    expected = {}
    for key, item in updates.items():
        original, patch = item["price_before"], item["patch"]
        target = parse_price(original) | patch
        if reverse:
            current = parse_price(before.get(key, {}).get("price"))
            old = parse_price(original)
            # A price publication can occur after the legacy backup. Restore only the legacy values.
            restored = {field: value for field, value in old.items() if field != PUBLISHED_PRICE_KEY}
            if isinstance(current, dict) and PUBLISHED_PRICE_KEY in current:
                restored[PUBLISHED_PRICE_KEY] = current[PUBLISHED_PRICE_KEY]
            if current == restored:
                continue
            if current != (restored | patch):
                raise ValueError(f"{key}: legacy price changed since backup")
            mutation = connection.execute("""
                UPDATE public.places SET price = %s::jsonb
                WHERE place_id = %s AND price = %s::jsonb
                RETURNING place_id
            """, (json.dumps(restored), key, json.dumps(current)))
            expected[key] = restored
        else:
            mutation = connection.execute("""
                UPDATE public.places SET price = price || %s::jsonb
                WHERE place_id = %s AND price = %s::jsonb
                RETURNING place_id
            """, (json.dumps(patch), key, original))
            expected[key] = target
        if mutation.rowcount != 1:
            raise ValueError(f"{key}: UPDATE did not match the backed-up price")
    connection.execute("SET CONSTRAINTS ALL IMMEDIATE")
    return expected


def write_results(path, rows):
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8-sig", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    temporary.replace(path)


def run(args, url):
    read_only = args.mode == "dry-run"
    if args.mode != "rollback":
        rows, approved, excluded = load_mapping(args.mapping, args.changes, args.review)
    with psycopg.connect(url, connect_timeout=10, autocommit=True, row_factory=dict_row) as connection:
        with connection.transaction():
            connection.execute("SET TRANSACTION READ ONLY" if read_only else "SET TRANSACTION READ WRITE")
            connection.execute("SET LOCAL lock_timeout = '5s'")
            connection.execute("SET LOCAL statement_timeout = '30s'")
            if not read_only:
                # Prevent concurrent catalog mutations during plan, backup and verification.
                connection.execute("LOCK TABLE public.places IN SHARE ROW EXCLUSIVE MODE")
            live = snapshot(connection)
            if args.mode == "rollback":
                backup = json.loads(args.backup.read_text(encoding="utf-8"))
                expected = diff(connection, live, backup["updates"], reverse=True)
                verify(live, snapshot(connection), expected, args.allow_updated_at)
                return len(expected)
            results, updates = audit(rows, approved, excluded, live)
            if not read_only:
                if live.keys() != rows.keys() or any(not valid_price(parse_price(row["price"])) for row in live.values()):
                    raise ValueError("apply requires the 900 mapped IDs and a valid live catalog")
                if updates:
                    with args.backup.open("x", encoding="utf-8") as output:
                        json.dump({"updates": updates}, output, ensure_ascii=False, indent=2)
                        output.flush()
                        os.fsync(output.fileno())
                    expected = diff(connection, live, updates)
                    if expected.keys() != updates.keys():
                        raise ValueError("UPDATE count does not match planned updates")
                    verify(live, snapshot(connection), expected, args.allow_updated_at)
                    for row in results:
                        if row["place_id"] in expected:
                            final = expected[row["place_id"]]
                            row.update(status="UPDATED", audit_reason="Đã cập nhật và kiểm tra trước commit.",
                                       final_min=final["min"], final_max=final["max"],
                                       final_status=final["price_status"])
    write_results(args.output, results)
    print(json.dumps({"catalog": len(live), "mapping": len(results), "eligible": len(updates),
                      "status": Counter(row["status"] for row in results),
                      "proposed_methods": Counter(rows[key]["method"] for key in updates),
                      "missing_ids": len(rows.keys() - live.keys()), "extra_ids": len(live.keys() - rows.keys())}))
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("dry-run", "apply", "rollback"))
    parser.add_argument("--mapping", type=Path)
    parser.add_argument("--changes", type=Path)
    parser.add_argument("--review", type=Path, default=ROOT / "scripts/place_price_review_900.json")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--backup", type=Path)
    parser.add_argument("--allow-updated-at", action="store_true",
                        help="permit the existing database trigger to touch updated_at on updated rows")
    args = parser.parse_args()
    if args.mode != "rollback" and not (args.mapping and args.changes and args.output):
        parser.error("dry-run and apply require --mapping, --changes and --output")
    if args.mode != "dry-run" and not args.backup:
        parser.error("apply and rollback require --backup")
    input_paths = [path.resolve() for path in (args.mapping, args.changes, args.review, args.output, args.backup) if path]
    if len(input_paths) != len(set(input_paths)):
        parser.error("input, output and backup paths must be distinct")
    if args.output and not args.output.parent.is_dir():
        parser.error("output directory must exist")
    url = os.environ.get("DATABASE_URL") or dotenv_values(ROOT / "backend/.env").get("DATABASE_URL")
    if not url:
        parser.error("DATABASE_URL is required")
    try:
        count = run(args, url.replace("postgresql+psycopg://", "postgresql://", 1))
    except psycopg.Error as exc:
        # PostgreSQL diagnostics can include connection details and input values.
        parser.exit(1, f"{type(exc).__name__}: {exc.sqlstate or 'database connection failed'}\n")
    except (OSError, ValueError, csv.Error) as exc:
        parser.exit(1, f"{exc}\n")
    if args.mode == "rollback":
        print(json.dumps({"restored": count}))


if __name__ == "__main__":
    main()
