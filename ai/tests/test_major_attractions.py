"""A trip with enough budget left visits one major attraction, in new plans and in reopened edits."""
import json
from pathlib import Path

import pytest

from ai.planning import scheduling_policy
from ai.planning.engine import CPSATPlanningEngine
from ai.planning.scheduling_policy import major_attractions
from ai.planning.solvers.alns import RouteSearch
from ai.planning.solvers.cp_sat import build_model
from ai.planning.validator import ItineraryValidator
from scripts.apply_catalog_quality import plan
from shared.contracts import PlanningInput, VisitDuration

ROOT = Path(__file__).resolve().parents[2]
PARK_COST = 600_000


def trip(*, budget=2_000_000, profile="utilization", minutes=240, cost=PARK_COST, baseline=None, avoid=()):
    data = json.loads((ROOT / "ai/tests/fixtures/planning_quality.json").read_text(encoding="utf-8"))
    data["budget"]["amount"] = budget
    data["optimization"]["budget_profile"] = profile
    data["solver_config"].update(time_limit_seconds=6, num_workers=2)
    data["avoid_place_ids"] = list(avoid)
    data["baseline"] = baseline
    park = next(place for place in data["candidate_places"] if place["place_id"] == "park")
    park.update(experience_type="theme_park", visit_duration_typical=minutes, score_places=40)
    park["estimated_total_cost"].update(min=cost, max=cost)
    if cost == 0:
        park["price_status"] = "ESTIMATED_FREE"
    if snapshot := (data.get("price_snapshots") or {}).get("park"):
        snapshot.update(normalized_min=cost, normalized_max=cost)
    return PlanningInput.model_validate(data)


def solve(p):
    result = CPSATPlanningEngine().solve(p)
    checked = ItineraryValidator().check(result.itinerary, p, metrics=result.metrics).validation
    assert checked.is_valid, [item.message for item in checked.violations]
    return result


def places(itinerary):
    return {a.place_id for day in itinerary.days for a in day.activities}


def test_a_ticketed_half_day_park_is_major_when_the_budget_covers_it():
    assert major_attractions(trip()) == {"park"}


@pytest.mark.parametrize("change", [
    {"budget": 1_000_000},           # Hotel and meals leave less than the ticket.
    {"profile": "economical"},
    {"minutes": 90},
    {"cost": 0},
    {"avoid": ("park",)},
])
def test_no_major_attraction_is_owed(change):
    assert major_attractions(trip(**change)) == frozenset()


def test_an_unreachable_park_is_not_major():
    p = trip()
    index = p.travel_time_matrix.locations.index("park")
    for matrix in (p.travel_time_matrix, p.travel_distance_matrix):
        for other in range(len(matrix.locations)):
            if other != index:
                matrix.values[index][other] = matrix.values[other][index] = None
    assert major_attractions(p) == frozenset()


def test_new_plan_visits_the_park_and_the_validator_agrees_on_its_value():
    result = solve(trip())
    assert "park" in places(result.itinerary)
    assert result.metrics["objective_components"]["P_major"] == 0

    result = solve(trip(budget=1_000_000))
    assert "P_major" not in result.metrics["objective_components"]


def test_route_search_starts_with_the_park_and_charges_for_missing_it():
    search = RouteSearch(build_model(trip()))
    hotel = next(iter(search.hotels))
    days = search.construct(hotel)
    assert "park" in {search.nodes[di][key].place_id for di, keys in enumerate(days) for key in keys}
    without = tuple(tuple(key for key in keys if search.nodes[di][key].place_id != "park")
                    for di, keys in enumerate(days))
    charged = search.trip_cost(hotel, without)[0] - search.trip_cost(hotel, days)[0]
    assert charged == pytest.approx(scheduling_policy.MAJOR_ATTRACTION_WEIGHT, abs=.5)


def accepted(adaptable):
    """The accepted plan of a trip that could not afford the park."""
    p = trip(profile="economical", avoid=("park",))
    plan = solve(p).itinerary
    assert "park" not in places(plan)
    return plan, {
        "hotel_id": plan.selected_hotel_id, "adaptable_days": adaptable,
        "activities": [{"day": day.day, "place_id": a.place_id, "kind": a.kind, "meal_type": a.meal_type,
                        "start_time": a.start_time} for day in plan.days for a in day.activities
                       if a.kind in {"visit", "meal"}]}


def test_an_edit_that_reopens_the_days_adds_the_park_and_keeps_hotel_and_meals():
    plan, baseline = accepted([1, 2])
    edited = solve(trip(baseline=baseline)).itinerary
    assert "park" in places(edited)
    assert edited.selected_hotel_id == plan.selected_hotel_id

    def meals(value):
        return {(day.day, a.meal_type) for day in value.days for a in day.activities if a.meal_type}
    assert meals(plan) <= meals(edited)


def test_an_edit_of_single_stops_does_not_add_the_park():
    _, baseline = accepted([])
    p = trip(baseline=baseline)
    assert major_attractions(p) == frozenset()
    assert "park" not in places(solve(p).itinerary)


def test_ba_na_is_reached_at_the_cable_car_station_for_half_a_day():
    access = json.loads((ROOT / "data/road_access.json").read_text(encoding="utf-8"))
    park, bridge = access["curated-da_nang-a29ad7176213"], access["curated-da_nang-8892ac137329"]
    assert (park["latitude"], park["longitude"]) == (bridge["latitude"], bridge["longitude"])
    # The catalog reader drops a duration that breaks its contract, so check the stored value.
    columns = ("name", "area_id", "primary_taxonomy", "price", "routing_latitude", "routing_longitude",
               "routing_label", "visit_duration")
    key = "curated-da_nang-a29ad7176213"
    changes, _ = plan("routing", {key: dict.fromkeys(columns) | {"place_id": key}}, {"locations": []})
    assert VisitDuration.model_validate(changes[key]["visit_duration"]).typical_minutes == 240


def test_vinpearl_nha_trang_is_reached_at_the_mainland_cable_car_station():
    access = json.loads((ROOT / "data/road_access.json").read_text(encoding="utf-8"))
    key = "curated-nha_trang-be36e430c0b9"
    station = access[key]
    # The island station is near 109.239 E. Cars can only reach the mainland one.
    assert 12.2021 < station["latitude"] < 12.2036 and 109.2169 < station["longitude"] < 109.2177
    columns = ("name", "area_id", "primary_taxonomy", "price", "routing_latitude", "routing_longitude",
               "routing_label", "visit_duration")
    changes, _ = plan("routing", {key: dict.fromkeys(columns) | {"place_id": key}}, {"locations": []})
    assert (changes[key]["routing_latitude"], changes[key]["routing_longitude"], changes[key]["routing_label"]) == (
        station["latitude"], station["longitude"], station["label"])
    # 300 minutes in the park plus the ride both ways.
    assert VisitDuration.model_validate(changes[key]["visit_duration"]).typical_minutes == 320
