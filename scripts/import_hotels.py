"""Validate the hotel bundle and import public.places in one transaction."""
import argparse
import csv
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
import json
import os
from pathlib import Path
import sys

from sqlalchemy import bindparam, create_engine, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import SQLAlchemyError

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "backend")]

from ai.agents.destination.catalog import AREA_CITIES
from ai.planning.place_references import place_key
from app.db.session import postgres_url
from app.repositories.hotel_catalog import HOTEL_CANDIDATES, planning_hotel
from shared.contracts import OpeningHours, PlanningHotel, clock_minutes


DATASET = ROOT / "data/hotel_data"
JSON_COLUMNS = ("accessibility_notes", "opening_hours", "photos", "visit_duration", "price")
INSERT_COLUMNS = (
    "place_id", "google_place_id", "name", "category", "types", "google_maps_url", "rating",
    "user_rating_count", "business_status", "latitude", "longitude", "address", "timezone",
    "reservation_required", "accessibility_notes", "source", "opening_hours_verified",
    "last_verified_at", "opening_hours", "photos", "visit_duration", "price", "description",
    "taxonomy_tags", "primary_taxonomy", "area_id",
)
EXTRA_COLUMNS = {"created_at", "updated_at", "embedding", "embedding_model", "embedding_hash", "embedded_at"}
UPSERT = text(f"""
    INSERT INTO public.places ({", ".join(INSERT_COLUMNS)})
    VALUES ({", ".join(f":{column}" for column in INSERT_COLUMNS)})
    ON CONFLICT (place_id) DO NOTHING
""").bindparams(*(bindparam(column, type_=JSONB(none_as_null=True)) for column in JSON_COLUMNS))
EXISTING_HOTELS = text("""
    SELECT place_id, name, address, latitude, longitude, area_id, price, category,
           primary_taxonomy, business_status
    FROM public.places
    WHERE place_id = ANY(CAST(:ids AS text[]))
       OR (area_id = ANY(CAST(:areas AS text[])) AND
           (category IN ('hotel', 'lodging') OR primary_taxonomy IN ('hotel', 'lodging')
            OR types && ARRAY['hotel','lodging']::text[]
            OR taxonomy_tags && ARRAY['hotel','lodging']::text[]))
""")


@dataclass
class HotelDataset:
    places: dict
    candidates: dict[str, PlanningHotel]


def require(condition, place_id, message):
    if not condition:
        raise ValueError(f"{place_id}: {message}")


def csv_by_id(path, *, columns=None):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if columns is not None:
            require(len(reader.fieldnames or ()) == len(columns)
                    and set(reader.fieldnames or ()) == columns, path.name, "unexpected columns")
        rows = {}
        for row in reader:
            place_id = row["place_id"]
            require(None not in row and None not in row.values() and place_id and place_id not in rows,
                    f"{path.name}:{reader.line_num}", "malformed row or duplicate ID")
            rows[place_id] = row
        return rows


def parse_place(raw):
    pid = raw["place_id"]
    require(all(not raw[column] for column in EXTRA_COLUMNS - {"created_at", "updated_at"}),
            pid, "embedding fields must be empty")
    row = {key: raw[key] or None for key in INSERT_COLUMNS}
    for key in (*JSON_COLUMNS, "types", "taxonomy_tags", "reservation_required", "opening_hours_verified"):
        if row[key] is not None:
            row[key] = json.loads(row[key])
    for key, cast in (("rating", Decimal), ("user_rating_count", int), ("latitude", float), ("longitude", float),
                      ("last_verified_at", datetime.fromisoformat)):
        row[key] = cast(row[key])
    require(row["category"] == row["primary_taxonomy"] == "hotel"
            and row["taxonomy_tags"] == ["hotel"] and set(row["types"]) == {"hotel", "lodging"}
            and row["area_id"] in AREA_CITIES and row["business_status"] == "OPERATIONAL",
            pid, "invalid hotel classification or area")
    require(all(row[key] and row[key].strip() for key in ("place_id", "name", "address", "source",
                                                        "description", "google_maps_url")),
            pid, "missing catalog identity or source")
    require(0 <= row["rating"] <= 5 and row["rating"] == row["rating"].quantize(Decimal("0.1"))
            and row["user_rating_count"] >= 0 and row["last_verified_at"].utcoffset() is not None,
            pid, "invalid rating, review count or timestamp")
    hours = OpeningHours.model_validate(row["opening_hours"])
    require(hours.timezone == row["timezone"] and row["opening_hours_verified"] is True
            and len(hours.weekly_schedule) == 7
            and {day.weekday for day in hours.weekly_schedule} == set(range(1, 8))
            and all(not day.is_closed and day.open == day.close == "00:00"
                    for day in hours.weekly_schedule), pid, "invalid 24-hour reception schedule")
    require(isinstance(row["photos"], list) and row["visit_duration"] is None
            and (row["accessibility_notes"] is None or isinstance(row["accessibility_notes"], list)),
            pid, "invalid catalog JSON for lodging")
    return row


def verify_details(row, raw, details, rating, hotel):
    pid = hotel.place_id
    price = row["price"]
    budget = price["hotel_budget"]
    defaults = budget["planning_defaults"]
    for key in ("area_id", "name", "address", "latitude", "longitude", "business_status"):
        require(details[key] == raw[key], pid, f"catalog/details mismatch for {key}")
    require((Decimal(rating["rating"]), int(rating["user_rating_count"])) ==
            (row["rating"], row["user_rating_count"])
            and (Decimal(rating["raw_rating"]) * 5 / Decimal(rating["raw_scale"])).quantize(
                Decimal("0.1"), rounding=ROUND_HALF_UP) == row["rating"]
            and rating["name"] == row["name"] and rating["area_id"] == row["area_id"]
            and rating["rating_source_url"], pid, "rating evidence mismatch")
    require((int(details["estimated_min_vnd"]), int(details["estimated_max_vnd"]),
             int(details["nightly_cost"]), details["currency"], details["price_status"],
             details["price_unit"], details["price_method"], details["price_segment"]) ==
            (price["min"], price["max"], hotel.nightly_cost, hotel.currency, price["price_status"],
             budget["unit"], budget["method"], budget["price_segment"])
            and details["price_source"] in budget["source_urls"], pid, "price evidence mismatch")
    if budget["method"] == "PUBLISHED_USD_NIGHTLY_RANGE_FIXED_PLANNING_FX":
        fx = budget["fx_vnd_per_usd"]
        require(budget["raw_currency"] == "USD" and fx > 0
                and Decimal(str(budget["raw_price_min"])) * fx == price["min"]
                and Decimal(str(budget["raw_price_max"])) * fx == price["max"], pid, "FX conversion mismatch")
    require(type(defaults["guests_per_room"]) is int
            and defaults["guests_per_room"] == int(details["planning_guests_per_room"]) > 0
            and budget["reference_occupancy"] == defaults["guests_per_room"]
            and (not details["published_reference_adult_occupancy"]
                 or int(details["published_reference_adult_occupancy"]) == budget["reference_occupancy"])
            and not details["max_guests_per_room"], pid, "occupancy assumption mismatch")
    policy = budget["check_in_policy"]
    require(policy["status"] == details["check_in_policy_status"]
            and budget["check_in_policy_source_url"], pid, "missing check-in/out policy evidence")
    for key in ("check_in", "check_out"):
        require(details[f"planning_{key}"] == getattr(hotel, key)
                and (policy[key] or "") == details[key]
                and (not policy[key] or policy[key] == getattr(hotel, key)),
                pid, f"{key} policy or planning mismatch")
    service = budget["hotel_service_minutes"]
    require(type(service) is int and service > 0 and clock_minutes(hotel.check_in) + service < 24 * 60
            and clock_minutes(hotel.check_out) >= service, pid, "service duration outside local day")
    breakfast = budget["breakfast_service"] or {}
    require((breakfast.get("policy") or "") == details["breakfast_service_policy"]
            and (breakfast.get("source_url") or "") == details["breakfast_service_source"]
            and (budget["breakfast_included"] is None and details["breakfast_included"] == ""
                 or budget["breakfast_included"] is False and details["breakfast_included"] == "false"
                 or budget["breakfast_included"] is True and details["breakfast_included"] == "true"),
            pid, "breakfast evidence mismatch")
    for key in ("start", "end"):
        field = f"breakfast_{key}"
        require(details[f"planning_{field}"] == getattr(hotel, field)
                and (breakfast.get(key) or "") == details[field]
                and (not breakfast.get(key) or breakfast[key] == getattr(hotel, field)),
                pid, f"{field} evidence or planning mismatch")
    require(details["planning_breakfast_included"] == str(hotel.breakfast_included).lower()
            and int(details["planning_breakfast_duration_minutes"]) == hotel.breakfast_duration_minutes
            and int(details["planning_score"]) == hotel.score, pid, "invalid planning defaults")


def validate_dataset(directory=DATASET):
    raw = csv_by_id(directory / "hotels_places_final_enriched.csv", columns=set(INSERT_COLUMNS) | EXTRA_COLUMNS)
    details = csv_by_id(directory / "hotel_details_final_enriched.csv")
    ratings = csv_by_id(directory / "hotel_rating_evidence_enriched.csv")
    payload = (directory / "planning_hotels_final_enriched.json").read_text(encoding="utf-8-sig")
    standalone = [PlanningHotel.model_validate(row) for row in json.loads(payload)]
    expected = {hotel.place_id: hotel for hotel in standalone}
    require(len(raw) == len(standalone) == 67 and raw.keys() == expected.keys() == details.keys() == ratings.keys(),
            directory, "expected 67 unique IDs matching across the bundle")
    places = {pid: parse_place(row) for pid, row in raw.items()}
    with (directory / "hotel_field_evidence.csv").open(encoding="utf-8-sig", newline="") as stream:
        evidence = {}
        for entry in csv.DictReader(stream):
            pid, field = entry["place_id"], entry["field"]
            key = (pid, field)
            require(pid in places and entry["name"] == places[pid]["name"]
                    and entry["source_url"] and entry["checked_date"] and field and key not in evidence,
                    pid, f"invalid or duplicate source evidence for {field}")
            evidence[key] = entry
    for field in ("name", "address", "google_place_id", "google_maps_url"):
        values = [place_key(row[field]) for row in places.values() if row[field]]
        require(len(set(values)) == len(values), directory, f"duplicate {field}")
    require(len({(row["latitude"], row["longitude"]) for row in places.values()}) == len(places),
            directory, "duplicate coordinates")
    for pid, row in places.items():
        hotel = planning_hotel(row)
        require(hotel == expected[pid], pid, "DB-to-PlanningHotel mapping differs from standalone JSON")
        verify_details(row, raw[pid], details[pid], ratings[pid], hotel)
        for field in ("business_status", "opening_hours", "accessibility_notes", "breakfast_service"):
            present = row.get(field) if field != "breakfast_service" else details[pid]["breakfast_service_policy"]
            require(bool(present) == ((pid, field) in evidence), pid, f"missing or unexpected evidence for {field}")
    return HotelDataset(places, expected)


def apply_dataset(connection, dataset):
    """Run inside a transaction. Preserve all existing records or abort on conflict."""
    ids = list(dataset.places)
    areas = sorted({row["area_id"] for row in dataset.places.values()})
    connection.execute(text("LOCK TABLE public.places IN SHARE ROW EXCLUSIVE MODE NOWAIT"))
    columns = set(connection.execute(text("""
        SELECT column_name FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = 'places'
    """)).scalars())
    require(set(INSERT_COLUMNS) <= columns, "public.places", "catalog migrations are missing")
    existing = connection.execute(EXISTING_HOTELS, {"ids": ids, "areas": areas}).mappings().all()
    identity = {(row["area_id"], field, place_key(row[field])): pid
                for pid, row in dataset.places.items() for field in ("name", "address")}
    present = set()
    for row in existing:
        pid = row["place_id"]
        if pid in dataset.places:
            new = dataset.places[pid]
            require(all(row[k] == new[k] for k in ("category", "primary_taxonomy", "business_status", "area_id"))
                    and place_key(row["address"] or "") == place_key(new["address"])
                    and planning_hotel(row) == dataset.candidates[pid]
                    and all(row["price"].get(k) == new["price"][k]
                            for k in ("min", "max", "hotel_budget")),
                    pid, "existing row differs from hotel bundle")
            present.add(pid)
        for field in ("name", "address"):
            other = identity.get((row["area_id"], field, place_key(row[field] or "")))
            require(other is None or other == pid, pid, f"possible duplicate hotel with {other}")
    additions = [row for pid, row in dataset.places.items() if pid not in present]
    if additions:
        connection.execute(UPSERT, additions)
    mapped = {}
    for area in areas:
        rows = connection.execute(HOTEL_CANDIDATES, {"area_id": area, "excluded": []}).mappings()
        mapped.update({row["place_id"]: planning_hotel(row) for row in rows if row["place_id"] in dataset.places})
    require(mapped == dataset.candidates, "public.places", "DB readback differs from validated candidates")
    return len(additions), len(present)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--dry-run", action="store_true", help="Run the entire DB import and roll it back")
    modes.add_argument("--apply", action="store_true", help="Commit after validating DB readback")
    parser.add_argument("--directory", type=Path, default=DATASET)
    args = parser.parse_args()
    try:
        dataset = validate_dataset(args.directory)
        print(f"Validated {len(dataset.places)} hotels across {len({r['area_id'] for r in dataset.places.values()})} areas.")
        if not (args.dry_run or args.apply):
            return
        url = os.environ.get("DATABASE_URL")
        if not url:
            raise ValueError("DATABASE_URL is required for a database dry run or apply")
        engine = create_engine(postgres_url(url), connect_args={"connect_timeout": 8})
        try:
            with engine.connect() as connection, connection.begin() as transaction:
                added, unchanged = apply_dataset(connection, dataset)
                if args.dry_run:
                    transaction.rollback()
        finally:
            engine.dispose()
        outcome = "rolled back" if args.dry_run else "committed"
        print(f"{outcome}: {added} inserted, {unchanged} existing rows unchanged.")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f"{exc}\n")
    except SQLAlchemyError as exc:
        original = getattr(exc, "orig", None)
        parser.exit(1, f"PostgreSQL import failed ({getattr(original, 'sqlstate', None) or type(exc).__name__}).\n")


if __name__ == "__main__":
    main()
