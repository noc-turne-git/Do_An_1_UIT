import json
import unittest
from decimal import Decimal
from pathlib import Path

from scripts.import_places_csv import CSV_FIELDS, read_csv, validate_row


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
