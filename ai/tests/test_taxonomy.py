import csv
import json
from collections import Counter
from pathlib import Path

import pytest
from pydantic import ValidationError

from ai.workflows.planning.mock_workflow import fixture
from ai.workflows.request_updates import RequestPatch, apply_changes
from ai.planning.constraint_planner import DeterministicConstraintPlanner, PlannerDefaults
from shared.contracts import TripRequest
from shared.taxonomy import TERMS, Taxonomy, interest_taxonomies, matches_interest, place_taxonomies, term_key


DATA = Path(__file__).resolve().parents[2] / "data"


def test_all_catalog_snapshot_rows_preserve_primary_and_secondary_taxonomies():
    files = [path for path in DATA.glob("places_*.csv") if path.name != "places_template.csv"]
    files.append(DATA / "hotel_data" / "hotels_places_final_enriched.csv")
    primary_counts = Counter()
    identifiers = set()
    multi_tag = 0
    for path in files:
        with path.open(encoding="utf-8-sig", newline="") as stream:
            for row in csv.DictReader(stream):
                primary = Taxonomy(row["primary_taxonomy"])
                raw_tags = row["taxonomy_tags"]
                tags = [Taxonomy(tag.strip()) for tag in
                        (json.loads(raw_tags) if raw_tags.startswith("[") else raw_tags.split("|"))]
                actual = place_taxonomies(primary, tags)
                assert row["place_id"] not in identifiers
                assert row["types"]
                assert primary in tags and actual[0] == primary and set(actual) == set(tags)
                assert all(matches_interest(actual, interest_taxonomies(tag.value)) for tag in tags)
                identifiers.add(row["place_id"])
                primary_counts[primary] += 1
                multi_tag += len(tags) > 1
    assert primary_counts == {
        "local_food": 188, "nature_scenery": 118, "culture_history": 110, "temple_religious": 109,
        "restaurant": 82, "hotel": 67, "photo_spot": 61, "shopping_market": 60, "museum": 54,
        "theme_park_entertainment": 44, "beach": 40, "island_boat_tour": 34,
    }
    assert len(identifiers) == 967
    assert multi_tag == 184


@pytest.mark.parametrize("tag", list(Taxonomy))
def test_labels_and_aliases_for_every_canonical_taxonomy(tag):
    vi, en, aliases = TERMS[tag]
    for alias in (tag.value, vi, en, *aliases):
        assert interest_taxonomies(f"  {alias.upper()}  ") == (tag,)
        assert interest_taxonomies(term_key(alias)) == (tag,)


def update_interests(request, interests):
    details = [item if isinstance(item, dict) else {"text": item} for item in interests]
    details = [dict(item, taxonomy_ids=item.get("taxonomy_ids", list(interest_taxonomies(item["text"]))))
               for item in details]
    return apply_changes(request, RequestPatch(changes=[
        {"path": "preferences.interests", "decision": "SPECIFIED",
         "value_json": json.dumps([item["text"] for item in details])},
        {"path": "preferences.taxonomy_interests", "decision": "SPECIFIED",
         "value_json": json.dumps(details)},
    ]))


def test_interest_edits_distinguish_hard_soft_and_preserve_place_references():
    request = TripRequest.model_validate(fixture("trip_request"))
    request.destination.must_visit = ["Địa điểm bắt buộc"]
    request.destination.avoid_places = ["Địa điểm cần tránh"]
    first = update_interests(request, [{"text": "bảo tàng", "is_hard": True}, "ẩm thực", "chỗ thú vị"])
    defaults = PlannerDefaults.model_validate(fixture("planner_defaults"))
    times = DeterministicConstraintPlanner().plan(first, defaults)
    assert [(item.value, item.taxonomy_ids) for item in times.required_interests] == [("bảo tàng", ["museum"])]
    assert [(item.value, item.taxonomy_ids, item.is_hard) for item in times.days[0].preferences] == [
        ("ẩm thực", ["local_food", "restaurant"], False), ("chỗ thú vị", [], False),
    ]
    assert first.meta.field_sources["preferences.interests"] == "user"
    second = update_interests(first, ["chụp ảnh", "ẩm thực"])
    assert not DeterministicConstraintPlanner().plan(second, defaults).required_interests
    assert second.preferences.interests == ["chụp ảnh", "ẩm thực"]
    assert second.destination.must_visit == request.destination.must_visit
    assert second.destination.avoid_places == request.destination.avoid_places


def test_unrecognized_taxonomy_and_unresolved_required_interest():
    request = TripRequest.model_validate(fixture("trip_request"))
    with pytest.raises(ValidationError, match="taxonomy_ids"):
        update_interests(request, [{"text": "bảo tàng", "taxonomy_ids": ["made_up_taxonomy"]}])
    unclear = update_interests(request, [{"text": "trải nghiệm đặc biệt", "is_hard": True}])
    assert unclear.preferences.has_unmapped_required_interest
    assert unclear.preserve_answers(request).preferences == unclear.preferences
