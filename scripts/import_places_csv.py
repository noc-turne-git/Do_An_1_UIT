"""Import a local CSV into public.places using DATABASE_URL and psycopg 3.

CSV column names match the database except for:
* visit_duration_minutes -> visit_duration (min/typical/max all equal, source csv)
* price_min_vnd + price_max_vnd -> price (min/max/currency/price_status)

A price requires both bounds. Zero/zero maps to VERIFIED_FREE and a positive
range maps to ESTIMATED. Blank optional values become SQL NULL. A blank
primary_taxonomy is allowed. Opening hours accept JSON or weekly schedules in Vietnam local time.
Embedding and its metadata are outside the CSV format and are never updated.
"""

import argparse
import csv
import json
import os
import re
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path


CSV_FIELDS = (
    "place_id", "name", "area_id", "primary_taxonomy", "taxonomy_tags", "types",
    "address", "latitude", "longitude", "rating", "user_rating_count",
    "business_status", "opening_hours", "visit_duration_minutes",
    "price_min_vnd", "price_max_vnd", "description",
)
DB_FIELDS = CSV_FIELDS[:13] + ("visit_duration", "price", "description")
FOOD = {"local_food", "seafood_dining", "restaurant", "street_food", "cafe", "scenic_cafe"}
SIGHTSEEING = {
    "beach", "nature_scenery", "island_boat_tour", "culture_history",
    "temple_religious", "museum", "theme_park_entertainment", "photo_spot",
    "adventure_sport", "shopping_market",
}
TAXONOMIES = FOOD | SIGHTSEEING | {"wellness_spa", "nightlife"}
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
HOURS_PATTERN = re.compile(
    r"(?:([A-Z][a-z]{2})(?:-([A-Z][a-z]{2}))? )?"
    r"((?:[01]\d|2[0-3]):[0-5]\d)-((?:[01]\d|2[0-3]):[0-5]\d)"
)


def weekly_hours(value):
    schedule = []
    for segment in value.split(";"):
        segment = segment.strip()
        if segment.endswith(" closed") and all(day in WEEKDAYS for day in segment[:-7].split(",")):
            continue
        match = HOURS_PATTERN.fullmatch(segment)
        if not match:
            return None
        first, last, opens, closes = match.groups()
        if first and (first not in WEEKDAYS or (last and last not in WEEKDAYS)):
            return None
        start = WEEKDAYS.index(first) if first else 0
        end = WEEKDAYS.index(last or first) if first else 6
        for offset in range((end - start) % 7 + 1):
            schedule.append({"weekday": (start + offset) % 7 + 1, "open": opens,
                             "close": closes, "is_closed": False})
    return {"timezone": "Asia/Ho_Chi_Minh", "weekly_schedule": schedule, "special_hours": []}


def bounded_number(value, field, lower, upper):
    if value is None:
        return None
    try:
        number = Decimal(value)
    except InvalidOperation:
        raise ValueError(f"{field} must be numeric") from None
    if not number.is_finite() or not lower <= number <= upper:
        raise ValueError(f"{field} must be between {lower} and {upper}")
    return number


def nonnegative_int(value, field, maximum):
    if value is None:
        return None
    try:
        number = int(value)
    except ValueError:
        raise ValueError(f"{field} must be an integer") from None
    if not 0 <= number <= maximum:
        raise ValueError(f"{field} must be between 0 and {maximum}")
    return number


def reject_json_constant(value):
    raise ValueError(f"invalid JSON constant {value}")


def validate_row(row):
    """Return database values for one CSV row or raise ValueError."""
    if None in row or any(row.get(field) is None for field in CSV_FIELDS):
        raise ValueError("row has a different number of fields than the header")
    values = {field: row[field].strip() or None for field in CSV_FIELDS}
    if any(value and "\x00" in value for value in values.values()):
        raise ValueError("row contains a NUL character")
    for field in ("place_id", "name"):
        if values[field] is None:
            raise ValueError(f"{field} is required")

    for field in ("taxonomy_tags", "types"):
        if values[field] is not None:
            values[field] = [item.strip() for item in values[field].split("|")]
            if "" in values[field]:
                raise ValueError(f"{field} contains an empty list item")
    tags = set(values["taxonomy_tags"] or ())
    primary = values["primary_taxonomy"]
    unknown = (tags | ({primary} if primary else set())) - TAXONOMIES
    if unknown:
        raise ValueError(f"unknown taxonomy: {', '.join(sorted(unknown))}")
    if primary and primary not in tags:
        raise ValueError("primary_taxonomy must be included in taxonomy_tags")

    for field, lower, upper in (("latitude", -90, 90), ("longitude", -180, 180), ("rating", 0, 5)):
        number = bounded_number(values[field], field, lower, upper)
        values[field] = float(number) if number is not None and field != "rating" else number
    max_int = 2**31 - 1
    values["user_rating_count"] = nonnegative_int(values["user_rating_count"], "user_rating_count", max_int)
    duration = nonnegative_int(values["visit_duration_minutes"], "visit_duration_minutes", max_int)
    values["visit_duration"] = None if duration is None else {
        "min_minutes": duration, "typical_minutes": duration,
        "max_minutes": duration, "source": "csv",
    }

    minimum, maximum = (
        nonnegative_int(values[field], field, 2**63 - 1)
        for field in ("price_min_vnd", "price_max_vnd")
    )
    values["price"] = None
    if minimum is not None or maximum is not None:
        if minimum is None or maximum is None:
            raise ValueError("price requires both bounds")
        if minimum > maximum or (minimum == 0 and maximum != 0):
            raise ValueError("price must be zero/zero or satisfy 0 < min <= max")
        values["price"] = {
            "min": minimum, "max": maximum, "currency": "VND",
            "price_status": "VERIFIED_FREE" if minimum == 0 else "ESTIMATED",
        }

    hours = values["opening_hours"]
    if hours is not None and (schedule := weekly_hours(hours)) is not None:
        hours = values["opening_hours"] = json.dumps(schedule)
    if hours is not None:
        try:
            parsed_hours = json.loads(hours, parse_constant=reject_json_constant)
        except (ValueError, RecursionError) as exc:
            raise ValueError(f"opening_hours has invalid JSON: {exc}") from None
        if not isinstance(parsed_hours, dict):
            raise ValueError("opening_hours must be a JSON object")
        # Keep the original JSON text so parsing does not round numeric literals.
    return {field: values[field] for field in DB_FIELDS}


def upsert_sql(force):
    json_fields = {"opening_hours", "visit_duration", "price"}
    placeholders = ", ".join("%s::jsonb" if field in json_fields else "%s" for field in DB_FIELDS)
    updates = [f"{field} = EXCLUDED.{field}" for field in DB_FIELDS[1:-1] if field != "price"]
    updates.append("""
        price = NULLIF(
            COALESCE(EXCLUDED.price, '{}'::jsonb)
            || (CASE WHEN jsonb_typeof(places.price) = 'object' THEN places.price ELSE '{}'::jsonb END
                - ARRAY['min', 'max', 'currency', 'price_status', 'scope', 'unit']),
            '{}'::jsonb
        )
    """)
    description = "EXCLUDED.description" if force else "COALESCE(places.description, EXCLUDED.description)"
    updates.append(f"description = {description}")
    return (
        f"INSERT INTO public.places ({', '.join(DB_FIELDS)}) VALUES ({placeholders}) "
        f"ON CONFLICT (place_id) DO UPDATE SET {', '.join(updates)}"
    )


def read_csv(path):
    valid, errors = [], []
    with path.open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source)
        header = reader.fieldnames or []
        if len(header) != len(CSV_FIELDS) or set(header) != set(CSV_FIELDS):
            raise ValueError("CSV header must contain each expected column exactly once")
        for row in reader:
            try:
                valid.append((reader.line_num, row, validate_row(row)))
            except ValueError as exc:
                errors.append((reader.line_num, row, str(exc)))
    return valid, errors


def import_batches(valid, errors, database_url, batch_size, force, *, atomic=False):
    import psycopg

    sql = upsert_sql(force)
    row_errors = (psycopg.DataError, psycopg.IntegrityError)

    def params(values):
        return tuple(json.dumps(values[field]) if isinstance(values[field], dict) else values[field]
                     for field in DB_FIELDS)

    if atomic:
        with psycopg.connect(database_url, connect_timeout=10) as connection, connection.cursor() as cursor:
            for offset in range(0, len(valid), batch_size):
                cursor.executemany(sql, [params(values) for _, _, values in valid[offset:offset + batch_size]])
            cursor.execute("SELECT count(*) FROM public.places WHERE place_id = ANY(%s)",
                           ([values["place_id"] for _, _, values in valid],))
            if cursor.fetchone()[0] != len(valid):
                raise ValueError("Imported place count does not match the CSV dataset")
        return valid

    imported = []
    with psycopg.connect(database_url, autocommit=True) as connection, connection.cursor() as cursor:
        for offset in range(0, len(valid), batch_size):
            batch = valid[offset:offset + batch_size]
            try:
                with connection.transaction():
                    cursor.executemany(sql, [params(values) for _, _, values in batch])
            except row_errors:
                for line, row, values in batch:
                    try:
                        cursor.execute(sql, params(values))
                    except row_errors as exc:
                        errors.append((line, row, exc.diag.message_primary or str(exc)))
                    else:
                        imported.append((line, row, values))
            else:
                imported.extend(batch)
    return imported


def write_errors(path, errors):
    with path.open("w", encoding="utf-8", newline="") as output:
        writer = csv.writer(output)
        writer.writerow(("line", *CSV_FIELDS, "extra_fields", "reason"))
        for line, row, reason in sorted(errors, key=lambda error: error[0]):
            writer.writerow((line, *(row.get(field) for field in CSV_FIELDS),
                             json.dumps(row[None], ensure_ascii=False) if None in row else None,
                             reason))


def report(rows, error_count):
    print(f"Rows read: {len(rows) + error_count}")
    print(f"Valid rows: {len(rows)}")
    print(f"Error rows: {error_count}")
    for field in ("area_id", "primary_taxonomy"):
        print(f"Distribution by {field}:")
        counts = Counter(values[field] for _, _, values in rows)
        for key in sorted(counts, key=lambda value: (value is None, value or "")):
            print(f"  {key if key is not None else '<NULL>'}: {counts[key]}")
    areas = defaultdict(set)
    for _, _, values in rows:
        if values["area_id"] is not None:
            areas[values["area_id"]].update(values["taxonomy_tags"] or ())
    for area, tags in sorted(areas.items()):
        for label, group in (("food", FOOD), ("sightseeing", SIGHTSEEING)):
            if not tags & group:
                print(f"Warning: {area} has no {label} places in this import")


def import_directory(directory, *, dry_run, batch_size, force):
    valid = []
    for path in sorted(directory.glob("places_*.csv")):
        if path.name == "places_template.csv":
            continue
        rows, errors = read_csv(path)
        if errors:
            line, _, reason = errors[0]
            raise ValueError(f"{path}:{line}: {reason}")
        valid.extend(rows)
    if not valid or len({values["place_id"] for _, _, values in valid}) != len(valid):
        raise ValueError("Expected a nonempty dataset with unique place IDs")
    if not dry_run:
        url = os.environ.get("DATABASE_URL")
        if not url:
            raise ValueError("DATABASE_URL is required for import")
        import_batches(valid, [], url.replace("postgresql+psycopg://", "postgresql://", 1),
                       batch_size, force, atomic=True)
    report(valid, 0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--file", type=Path)
    source.add_argument("--directory", type=Path, help="Import places_*.csv together, excluding the template")
    parser.add_argument("--dry-run", action="store_true", help="Validate and print statistics without writing files or DB")
    parser.add_argument("--batch-size", type=int, default=500)
    parser.add_argument("--force", action="store_true", help="Overwrite existing descriptions, including with NULL")
    args = parser.parse_args()
    if args.batch_size < 1:
        parser.error("--batch-size must be positive")

    if args.directory:
        try:
            import_directory(args.directory, dry_run=args.dry_run, batch_size=args.batch_size, force=args.force)
        except (OSError, ValueError, csv.Error, ImportError) as exc:
            parser.exit(1, f"{exc}\n")
        return
    errors_path = args.file.with_name("import_errors.csv")
    try:
        if not args.dry_run and (
            args.file.resolve() == errors_path.resolve()
            or (errors_path.exists() and args.file.samefile(errors_path))
        ):
            parser.error("input file cannot also be the error report")
        valid, errors = read_csv(args.file)
        if not args.dry_run:
            if valid:
                database_url = os.environ.get("DATABASE_URL")
                if not database_url:
                    parser.error("DATABASE_URL is required for import")
                # The backend also supports SQLAlchemy-style PostgreSQL URLs.
                database_url = database_url.replace("postgresql+psycopg://", "postgresql://", 1)
                valid = import_batches(valid, errors, database_url, args.batch_size, args.force)
            write_errors(errors_path, errors)
            print(f"Error report: {errors_path}")
    except (OSError, ValueError, csv.Error, ImportError) as exc:
        parser.exit(1, f"{exc}\n")
    report(valid, len(errors))


if __name__ == "__main__":
    main()
