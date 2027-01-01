"""Shared tickets, boat venues, audience fares, rooms, supply gaps and Agent A needs."""
from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError

from ai.agents.budget.contracts import Group, PublishedPrice, Unit
from ai.agents.budget.hotel_prices import charged_rooms, read_hotel_rate, room_occupancies
from ai.agents.budget.price_rules import price_rules
from ai.agents.budget.prices import needs_boat_transit
from ai.agents.destination.needs import contradictions, normalize_needs, repeated_questions
from ai.planning.engine import CPSATPlanningEngine
from ai.planning.handoff_adapter import build_planning_input
from ai.planning.validator import ItineraryValidator
from ai.workflows.planning.planning_response import _activity_cost
from ai.workflows.request_updates import RequestPatch, apply_changes, empty_request
from shared.contracts import DestinationResult, PlanningInput, SharedPass, TripRequest
from shared.errors import ApplicationError
from test_budget_acceptance import input_for, place, price_row, run
from test_budget_prices import snapshot  # noqa: F401
from test_budget_published_conditions import resolve, reviewed, trip

HUE = "hue_citadel_admission"


# --- Shared tickets in the engine -------------------------------------------------

@pytest.fixture
def pass_trip():
    path = Path(__file__).parent/"fixtures/planning_quality.json"
    p = PlanningInput.model_validate_json(path.read_text(encoding="utf-8"))
    p.solver_config.time_limit_seconds = 3
    p.must_visit_place_ids = ["park", "walk"]
    return p


def with_pass(p, valid_days=1):
    fare = p.candidate_places[0].estimated_total_cost
    ticket = SharedPass(product_key="pair", place_ids=["park", "walk"], cost=fare, valid_days=valid_days)
    return PlanningInput.model_validate(p.model_dump() | {"shared_passes": [ticket.model_dump()]})


def solve(p):
    result = CPSATPlanningEngine().solve(p)
    assert result.native_status in {"OPTIMAL", "FEASIBLE"}, result.statistics
    report = ItineraryValidator().check(result.itinerary, p, metrics=result.metrics)
    assert report.validation.is_valid, report.as_dict()
    return result.itinerary


def ticket_costs(itinerary):
    return [(day.day, activity.estimated_total_cost.max) for day in itinerary.days for activity in day.activities
            if activity.shared_pass_key]


@pytest.mark.parametrize("days", [1, 2])
def test_same_day_visits_share_one_charge(pass_trip, days):
    pass_trip.time_constraints.days = pass_trip.time_constraints.days[:1]
    pass_trip.hotel_candidates, pass_trip.hotel_nights = [], 0
    day = pass_trip.time_constraints.days[0]
    day.start_location_id = day.end_location_id = "hotel"
    itinerary = solve(with_pass(pass_trip, days))
    assert sorted(cost for _, cost in ticket_costs(itinerary)) == [0, 60000]
    paid, covered = [a for a in itinerary.days[0].activities if a.shared_pass_key]
    assert (paid.estimated_total_cost.max, covered.estimated_total_cost.max) == (60000, 0)
    assert _activity_cost(covered, "VND") == "Đã gồm trong vé chung"


def test_required_places_on_one_ticket_fit_a_budget_for_one_ticket(pass_trip):
    pass_trip.time_constraints.days = pass_trip.time_constraints.days[:1]
    pass_trip.hotel_candidates, pass_trip.hotel_nights = [], 0
    day = pass_trip.time_constraints.days[0]
    day.start_location_id = day.end_location_id = "hotel"
    day.meal_windows = []
    pass_trip.budget.amount = 60000
    assert CPSATPlanningEngine().solve(pass_trip).native_status == "INFEASIBLE"
    itinerary = solve(with_pass(pass_trip))
    assert itinerary.summary.total_cost.max == 60000


@pytest.mark.parametrize("valid_days,charges", [(1, 2), (2, 1)])
def test_ticket_is_charged_again_only_after_it_expires(pass_trip, valid_days, charges):
    from shared.contracts import PlaceVisitRequirement
    fields = PlaceVisitRequirement.model_fields
    assert "day" in fields
    pass_trip.visit_requirements = [PlaceVisitRequirement.model_validate(dict(
        place_reference=key, place_id=key, day=day, is_hard=True, provenance={"source": "user", "evidence": key}))
        for key, day in (("park", 1), ("walk", 2))]
    costs = ticket_costs(solve(with_pass(pass_trip, valid_days)))
    assert {day for day, _ in costs} == {1, 2}
    assert sum(cost > 0 for _, cost in costs) == charges


@pytest.mark.parametrize("tamper", ["cost", "key"])
def test_validator_rejects_a_changed_shared_charge(pass_trip, tamper):
    p = with_pass(pass_trip)
    itinerary = solve(p)
    activity = next(a for day in itinerary.days for a in day.activities if a.shared_pass_key)
    if tamper == "cost":
        activity.estimated_total_cost.min = activity.estimated_total_cost.max = 0
    else:
        activity.shared_pass_key = None
    report = ItineraryValidator().check(itinerary, p)
    assert not report.validation.is_valid
    assert "price_integrity" in str(report.as_dict())


def test_pass_members_must_be_candidates_with_the_pass_fare(pass_trip):
    p = with_pass(pass_trip).model_dump()
    p["shared_passes"][0]["cost"]["max"] += 1
    with pytest.raises(ValidationError, match="shared pass"):
        PlanningInput.model_validate(p)


# --- Agent C prices ---------------------------------------------------------------

def hue_rows(*places, **changes):
    return [price_row(item, 200_000, scope="hue_citadel_shared_admission", shared_cost_key=HUE,
                      requires_conditions=True, **changes) for item in places]


def test_priced_ticket_reaches_the_handoff_with_one_fare(snapshot):  # noqa: F811
    first, second = place("gate", must=True), place("palace", must=True)
    data = input_for(first, second, amount=5_000_000)
    rows = hue_rows(first, second)
    rows[1].price["agent_c_budget"]["default_rate"].update(min_vnd=150_000, max_vnd=180_000, price_status="ESTIMATED")
    evaluation, handoff = run(snapshot, data, rows)
    fares = {(item.price_min, item.price_max, item.shared_cost_key) for item in evaluation.places}
    assert fares == {(200_000, 200_000, HUE)}
    assert "shared_ticket_fare_from:gate" in next(p for p in evaluation.places if p.place_id == "palace").warnings
    assert not handoff.shared_purchase_exclusions


@pytest.mark.parametrize("required", [True, False])
def test_boat_only_place_is_priced_but_never_scheduled(snapshot, required):  # noqa: F811
    boat, museum = place("candidate-boat", must=required), place("museum")
    data = input_for(boat, museum, amount=5_000_000)
    rows = [price_row(boat, 100_000, scope="island_ferry_round_trip", unit=Unit.ROUND_TRIP, requires_conditions=True),
            price_row(museum)]
    evaluation, handoff = run(snapshot, data, rows)
    assert needs_boat_transit(next(p for p in evaluation.places if p.place_id == boat.place_id))
    exclusion, = handoff.shared_purchase_exclusions
    assert (exclusion.reason_code, exclusion.required) == ("boat_transit_unsupported", required)
    if required:
        with pytest.raises(ApplicationError) as error:
            build_planning_input(handoff, travel_time_matrix=None, travel_distance_matrix=None, weights={},
                                 optimization={}, solver_config={})
        assert error.value.code == "boat_transit_unsupported"


def height_tariff():
    payload = reviewed(unit=Unit.VISIT, service_scope="theme_park_day_pass", price_status="VERIFIED_PRICE",
                       requires_conditions=True)
    base = {"min_vnd": 200_000, "max_vnd": 200_000, "price_status": "VERIFIED_PRICE", "currency": "VND",
            "unit": Unit.VISIT, "source_urls": ["https://example.com/fare"]}
    payload["resolution"].update(route="MATCH_SOURCE_TARIFF", conditional_rates=[
        base | {"conditions": ["adult"], "audience": {"group": "adult"}},
        base | {"conditions": ["child"], "min_vnd": 120_000, "max_vnd": 120_000,
                "audience": {"group": "child", "min_height_cm": 100, "max_height_cm": 140}},
        base | {"conditions": ["small"], "min_vnd": 0, "max_vnd": 0, "price_status": "VERIFIED_FREE",
                "audience": {"group": "child", "max_height_cm": 100}},
    ])
    return payload


def test_child_fare_uses_height_and_falls_back_to_the_adult_fare_without_it(snapshot):  # noqa: F811
    payload = height_tariff()
    family = dict(children=2, party_size=4, children_ages=(4, 8))
    known = resolve(payload, context=trip(**family, children_heights_cm=(95, 125)))
    assert known.booking_total_vnd == 2*200_000 + 120_000
    assert resolve(payload, context=trip(**family)).price_min is None

    park = place("park", "theme_park")
    data = input_for(park, amount=9_000_000, adults=2)
    data.request.travelers = type(data.request.travelers)(adults=2, children=2, children_ages=[4, 8])
    row = price_row(park)
    row.price["agent_c_budget"] = payload
    estimate = run(snapshot, data, [row])[0].places[0]
    assert (estimate.price_min, estimate.price_status) == (200_000, "ESTIMATED")
    assert "child_fare_estimated_from_adult" in estimate.warnings


@pytest.mark.parametrize("day,amount", [
    (date(2026, 12, 22), (350_000, 350_000)), (date(2026, 12, 26), (400_000, 400_000)),
    (date(2027, 1, 1), (500_000, 500_000)), (None, (350_000, 500_000)),
])
def test_day_type_selects_the_published_fare(day, amount):
    from ai.agents.budget.published_conditions import day_fare
    published = PublishedPrice.model_validate(reviewed())
    assert day_fare(published, "curated-ninh_binh-25004423f0eb", (day,)) == amount


def test_reviewed_exceptions_expire_with_their_evidence():
    key = "curated-ninh_binh-25004423f0eb"
    current = PublishedPrice.model_validate(reviewed())
    changed = current.model_copy(update={"dataset_sha256": "c" * 64})
    assert price_rules().place(key, current).day_fares and not price_rules().place(key, changed).day_fares


def test_large_room_is_charged_by_guests_when_it_has_no_own_rate():
    rate = read_hotel_rate({
        "min": 200_000, "max": 300_000, "currency": "VND", "price_status": "ESTIMATED",
        "hotel_budget": {"unit": "VND_PER_ROOM_NIGHT", "reference_occupancy": 2, "reference_room_type": "Double",
                         "nightly_cost_vnd": 250_000, "confidence": "LOW",
                         "source_urls": ["https://example.test/rates"], "method": "fixture", "note": "Reference",
                         "raw_currency": "USD", "raw_price_min": 8, "raw_price_max": 12, "planning_defaults": {}},
        "room_profile": {"rooms": [{"name": "Double", "max_occupancy_estimate": 2},
                                   {"name": "Family", "max_occupancy_estimate": 4}]}})
    assert "Family" in rate.default_rate.conditions
    assert room_occupancies(5, 2, None, 4) == room_occupancies(5, 2, None)
    assert charged_rooms(rate, (2, 2)) == 2
    assert charged_rooms(rate, (4,)) == 2 and charged_rooms(rate, (3, 2)) == 3
    assert charged_rooms(rate, (5,)) == 0
    assert charged_rooms(rate.model_copy(update={"hotel_max_occupancy": None}), (3,)) == 0


# --- Supply gaps ------------------------------------------------------------------

def test_supply_gaps_name_what_agent_b_should_look_for(snapshot):  # noqa: F811
    museum = place("museum")
    data = input_for(museum, amount=50_000_000, includes=("tickets", "food"))
    evaluation, _ = run(snapshot, data, [price_row(museum)])
    gaps = {(gap.reason, gap.group, gap.role): gap for gap in evaluation.supply_gaps}
    lunch = gaps["MISSING_CANDIDATES", Group.FOOD, "lunch"]
    assert lunch.available == 0 and lunch.missing == lunch.needed
    under = [gap for gap in evaluation.supply_gaps if gap.reason == "BELOW_SPENDING_TARGET"]
    assert under and all(gap.price_per_person_vnd.min > 0 and gap.shortfall_group_vnd > 0 for gap in under)
    visit = next(gap for gap in evaluation.supply_gaps if gap.group == Group.SIGHTSEEING)
    assert visit.exclude_place_ids == ["museum"]
    # No venue costs the full share of a large budget, so one dearer than the museum is enough.
    price = next(item for item in evaluation.places if item.place_id == "museum")
    assert next(gap for gap in under if gap.role == "visit").price_per_person_vnd.min == int((price.price_min + price.price_max) / 2) + 1


# --- Agent A ----------------------------------------------------------------------

def request_with(**changes):
    data = empty_request().model_dump(mode="json")
    for path, value in changes.items():
        group, _, name = path.partition("__")
        if name:
            data[group][name] = value
        else:
            data[group] = value
    return TripRequest.model_validate(data)


def patch(*changes):
    import json
    return RequestPatch(changes=[dict(path=path, value_json=json.dumps(value), decision="SPECIFIED")
                                 for path, value in changes])


def test_needs_separate_requirements_from_preferences_without_changing_the_request():
    evidence = {"source": "user", "evidence": "x"}
    request = request_with(
        destination__must_visit=["Đại Nội"], destination__preferred_areas=["ven biển"],
        travelers={"adults": 2, "children": 1, "children_ages": [6]}, trip__lodging_nights=1,
        meal_requirements=[{"role": "dinner", "is_hard": True, "provenance": evidence},
                           {"role": "lunch", "is_hard": False, "provenance": evidence}],
        omitted_meals=[{"role": "breakfast"}])
    before = request.model_dump_json()
    needs = normalize_needs(request)
    assert needs["required"] == {"must_visit": ["Đại Nội"]} and needs["preferred"] == {"areas": ["ven biển"]}
    assert [needs["meals"][key][0]["role"] for key in ("required", "preferred", "omitted")] == [
        "dinner", "lunch", "breakfast"]
    assert needs["party"] == {"adults": 2, "children": 1, "children_ages": [6]}
    assert "travelers.children_ages" in needs["answered_fields"]
    assert request.model_dump_json() == before


def test_agent_a_cannot_ask_again_for_an_answered_field():
    request = apply_changes(empty_request(), patch(("travelers.adults", 2)), model_patch=True)
    def ask(*fields):
        return DestinationResult.model_validate(dict(
            request_type="INSUFFICIENT", selection_status="needs_more_info", selected_region=None,
            candidate_regions=[], missing_fields=[], selection_reason="x",
            information_requests=[dict(purpose="trip_request", fields=list(fields), reason="x")]))
    assert repeated_questions(request, ask("travelers.adults", "budget.amount")) == ["travelers.adults"]
    assert repeated_questions(request, ask("budget.amount")) == []


@pytest.mark.parametrize("changes,message", [
    ([("travelers.children_ages", [6])], "travelers.children is required"),
    ([("trip.lodging_required", False), ("trip.room_requirement", {"room_count": 1})], "room_requirement conflicts"),
    ([("trip.lodging_required", True), ("trip.lodging_nights", 0)], "lodging_nights=0"),
    ([("trip.duration_days", 2), ("omitted_meals", [{"role": "lunch", "day": 3}])], "after day 2"),
    ([("omitted_meals", [{"role": "dinner"}]),
      ("meal_requirements", [{"role": "dinner", "is_hard": True,
                              "provenance": {"source": "user", "evidence": "ăn tối"}}])], "omitted_meals skips"),
])
def test_contradicting_fields_go_back_to_the_model(changes, message):
    with pytest.raises(ValueError, match=message):
        apply_changes(empty_request(), patch(*changes), model_patch=True)


def test_an_unrelated_edit_does_not_reopen_an_old_contradiction():
    request = request_with(travelers={"adults": 2, "children": None, "children_ages": [6]})
    assert contradictions(request, {"budget.amount"}) == []
    assert contradictions(request, {"travelers.children_ages"})


def test_heights_are_optional_and_leave_old_payloads_unchanged():
    assert "children_heights_cm" not in empty_request().model_dump(mode="json")["travelers"]
    request = apply_changes(empty_request(), patch(("travelers.children", 1), ("travelers.children_heights_cm", [110])),
                            model_patch=True)
    assert request.travelers.children_heights_cm == [110]
    with pytest.raises(ValidationError):
        apply_changes(request, patch(("travelers.children_heights_cm", [110, 120])), model_patch=True)
