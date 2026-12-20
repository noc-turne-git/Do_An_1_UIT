import json
import unittest
import os
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict
from psycopg.types.json import Jsonb

from scripts.import_places_csv import CSV_FIELDS, DB_FIELDS, read_csv, upsert_sql, validate_row
from scripts.update_place_prices import diff


class ValidatePlaceRowTests(unittest.TestCase):
    def row(self, **values):
        row = dict.fromkeys(CSV_FIELDS, "")
        row.update(place_id="sample", name="Sample")
        row.update(values)
        return row

    def test_optional_blanks_become_null(self):
        values = validate_row(self.row(name=" Sample ", description="  "))
        self.assertEqual(values.pop("name"), "Sample")
        self.assertEqual(values.pop("place_id"), "sample")
        self.assertTrue(all(value is None for value in values.values()))

    def test_maps_typed_values(self):
        values = validate_row(self.row(
            taxonomy_tags="local_food | restaurant", primary_taxonomy="restaurant",
            types="food|restaurant", rating="5.0", user_rating_count="12",
            latitude="-90", longitude="180", opening_hours='{"weekly_schedule":[]}',
            visit_duration_minutes="45", price_min_vnd="25000", price_max_vnd="50000",
        ))
        self.assertEqual(values["taxonomy_tags"], ["local_food", "restaurant"])
        self.assertEqual(values["types"], ["food", "restaurant"])
        self.assertEqual(values["rating"], Decimal("5.0"))
        self.assertEqual(values["user_rating_count"], 12)
        self.assertEqual((values["latitude"], values["longitude"]), (-90.0, 180.0))
        self.assertEqual(values["opening_hours"], '{"weekly_schedule":[]}')
        self.assertEqual(values["visit_duration"], {
            "min_minutes": 45, "typical_minutes": 45, "max_minutes": 45, "source": "csv",
        })
        self.assertEqual(values["price"], {
            "min": 25000, "max": 50000, "currency": "VND", "price_status": "ESTIMATED",
        })

    def test_accepts_free_price(self):
        values = validate_row(self.row(price_min_vnd="0", price_max_vnd="0"))
        self.assertEqual(values["price"]["price_status"], "VERIFIED_FREE")

    def test_converts_split_weekly_hours_from_city_csv(self):
        values = self.row(opening_hours="Tue-Thu 07:30-10:30; Sat-Sun 07:30-11:00; Mon,Fri closed")
        hours = json.loads(validate_row(values)["opening_hours"])
        self.assertEqual(hours["timezone"], "Asia/Ho_Chi_Minh")
        self.assertEqual(
            [(schedule["weekday"], schedule["close"]) for schedule in hours["weekly_schedule"]],
            [(2, "10:30"), (3, "10:30"), (4, "10:30"), (6, "11:00"), (7, "11:00")],
        )

    def test_invalid_rows(self):
        cases = [
            ({"place_id": ""}, "place_id is required"),
            ({"name": " "}, "name is required"),
            ({"taxonomy_tags": "cafe|unknown"}, "unknown taxonomy"),
            ({"primary_taxonomy": "unknown"}, "unknown taxonomy"),
            ({"primary_taxonomy": "cafe", "taxonomy_tags": "museum"}, "must be included"),
            ({"types": "food|"}, "empty list item"),
            ({"rating": "5.01"}, "rating"),
            ({"rating": "NaN"}, "rating"),
            ({"latitude": "-91"}, "latitude"),
            ({"longitude": "181"}, "longitude"),
            ({"opening_hours": "{"}, "invalid JSON"),
            ({"opening_hours": "[]"}, "JSON object"),
            ({"opening_hours": '{"x":NaN}'}, "invalid JSON"),
            ({"user_rating_count": "-1"}, "user_rating_count"),
            ({"visit_duration_minutes": "1.5"}, "visit_duration_minutes"),
            ({"price_min_vnd": "1"}, "both bounds"),
            ({"price_min_vnd": "0", "price_max_vnd": "1"}, "price must"),
            ({"price_min_vnd": "2", "price_max_vnd": "1"}, "price must"),
        ]
        for values, message in cases:
            with self.subTest(values=values), self.assertRaisesRegex(ValueError, message):
                validate_row(self.row(**values))

    def test_rejects_short_and_long_rows(self):
        short = self.row()
        del short["description"]
        for row in (short, {**self.row(), None: ["extra"]}):
            with self.assertRaisesRegex(ValueError, "number of fields"):
                validate_row(row)

    def test_template_rows_are_valid(self):
        template = Path(__file__).resolve().parents[2] / "data" / "places_template.csv"
        valid, errors = read_csv(template)
        self.assertEqual(errors, [])
        self.assertEqual(len(valid), 3)


@pytest.mark.postgres
def test_import_idempotently_protects_published_price_and_legacy_rollback():
    url = os.getenv("IMPORT_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set IMPORT_TEST_DATABASE_URL to a dedicated local PostgreSQL test database")
    target = conninfo_to_dict(url.replace("postgresql+psycopg://", "postgresql://", 1))
    assert target.get("host") in {"localhost", "127.0.0.1", "::1"}
    assert "test" in target.get("dbname", "").lower()
    price = {"min": 100, "max": 200, "currency": "VND", "price_status": "ESTIMATED"}
    protected = {"agent_c_budget": {"schema_version": 1, "default_rate": {"min_vnd": 0}}, "other_namespace": {"x": 1}}
    with psycopg.connect(**target) as connection:
        assert connection.execute("SELECT to_regclass('public.places')").fetchone()[0] is None
        columns = ", ".join(f"{name} jsonb" if name in {"price", "opening_hours", "visit_duration"}
                            else f"{name} text" for name in DB_FIELDS)
        connection.execute(f"CREATE TABLE public.places ({columns}, PRIMARY KEY (place_id))")
        connection.execute("INSERT INTO public.places (place_id, price) VALUES (%s, %s)",
                           ("existing", Jsonb(protected | price)))

        def import_price(value):
            row = {"place_id": "existing", "name": "Test", "price": Jsonb(value) if value else None}
            for force in (False, True):
                connection.execute(upsert_sql(force), tuple(row.get(field) for field in DB_FIELDS))
                yield connection.execute("SELECT price FROM public.places").fetchone()[0]

        updated = price | {"min": 150}
        assert list(import_price(updated)) == [protected | updated] * 2
        assert list(import_price(None)) == [protected] * 2
        new_price = updated | {"max": 250}
        assert list(import_price(new_price)) == [protected | new_price] * 2
        backup = {"existing": {"price_before": json.dumps({"other_namespace": {"x": 1}} | updated),
                               "patch": {"max": 250}}}
        expected = diff(connection, {"existing": {"price": json.dumps(protected | new_price)}}, backup, reverse=True)
        assert expected == {"existing": protected | updated}
        assert connection.execute("SELECT price FROM public.places").fetchone()[0] == protected | updated
        connection.rollback()
