"""Regression coverage for the standalone Agent C acceptance findings."""
import asyncio
from fractions import Fraction
from uuid import UUID

import pytest

from ai.agents.budget.agent import BudgetAgent
from ai.agents.budget.contracts import BudgetInput, CatalogPrice, Group, PriceSelection, Unit
from ai.agents.budget.coverage import match_distinct
from ai.agents.llm import LLMResponse, MockLLMAdapter
from ai.config import AISettings
from ai.workflows.planning.planning_handoff import PlanningHandoff, prepare_planning_handoff
from ai.workflows.planning.score_aggregation import ScoreWeights
from shared.contracts import MealWindow, SpecialHours, WeeklyHours
from shared.errors import ApplicationError
from test_budget_agent import UnitCatalog, make_input
from test_budget_prices import published_payload, snapshot
from test_planning_handoff import candidate


def place(key, category="museum", *, must=False):
    item = candidate(key, must=must)
    return item.model_copy(update={"category": category, "types": [category],
                                   "opening_hours": item.opening_hours.model_copy(
                                       update={"weekly_schedule": [], "special_hours": []})})


def input_for(*places, amount=100_000, scope="whole_trip", adults=3, includes=("tickets",), nights=None):
    data = make_input(list(places))
    data.request.destination.must_visit = []
    data.request.destination.avoid_places = []
    budget = data.request.budget
    data.request.budget = type(budget).model_validate(budget.model_dump() | {
        "amount": amount, "scope": scope, "includes": list(includes), "excludes": [], "max_overrun_percent": 0,
    })
    data.request.travelers.adults = adults
    data.request.travelers.children = 0
    data.accommodation_nights = nights
    for day in data.time_constraints.days:
        day.target_activity_count.min.is_hard = False
    return data


def price_row(item, low=30_000, high=None, scope="admission", unit=Unit.VISIT, **changes):
    payload = published_payload(min_vnd=low, max_vnd=high if high is not None else low,
                                unit=unit, service_scope=scope, price_status="VERIFIED_PRICE", **changes)
    return CatalogPrice(place_id=item.place_id, name=item.name, area_id="fixture",
                        primary_taxonomy=item.category, category=item.category, types=item.types,
                        taxonomy_tags=item.types, price={"agent_c_budget": payload})


def run(snapshot, data, rows=(), adapter=None):
    llm = adapter or MockLLMAdapter([TimeoutError(), TimeoutError()])
    result = asyncio.run(BudgetAgent(AISettings(), UnitCatalog(rows), snapshot, llm=llm).evaluate(data))
    handoff = prepare_planning_handoff(UUID(int=1), data, result, 1.1, ScoreWeights())
    return result, handoff


@pytest.mark.parametrize("retry_succeeds", [True, False])
def test_activity_count_validation_returns_structured_error_to_budget_model(snapshot, retry_succeeds):
    from ai.agents.budget.demand import day_limits, fallback_preference, normalize_input

    meal = place("lunch", "restaurant")
    data = input_for(meal, includes=("food",), nights=0)
    day = data.time_constraints.days[0]
    day.meal_windows = [MealWindow(type="lunch", start="11:30", end="13:00",
                                   duration_minutes=40, required=True)]
    day.target_activity_count.min.value = day.target_activity_count.target.value = 1
    day.target_activity_count.max.value = 1
    day.target_activity_count.min.is_hard = day.target_activity_count.max.is_hard = True
    correct = fallback_preference(normalize_input(data), day_limits(data), {}, []).model_dump(mode="json")
    invalid = {**correct, "days": [correct["days"][0] | {"cafe": 1}, *correct["days"][1:]]}
    response = correct if retry_succeeds else invalid
    llm = MockLLMAdapter([LLMResponse(kind="final", output=invalid),
                          LLMResponse(kind="final", output=response), TimeoutError()])
    if retry_succeeds:
        result, _ = run(snapshot, data, adapter=llm)
        attempts = [attempt for attempt in result.llm_attempts if attempt.task == "budget_preferences"]
        assert [attempt.output_accepted for attempt in attempts] == [False, True]
        assert result.trip_budget.preference.days[0].model_dump(mode="json") == correct["days"][0]
    else:
        with pytest.raises(ApplicationError, match="failed activity count validation"):
            run(snapshot, data, adapter=llm)
    assert "day_1_activity_count" in str(llm.requests[1].messages)
    assert len([request for request in llm.requests if "counted_meals" in request.messages[0]["content"]]) == 2


def test_previous_date_special_hours_survive_budget_and_solver_projection():
    from datetime import date

    from ai.agents.budget.coverage import availability
    from ai.planning.constraints import opening_windows

    item = place("overnight")
    item.hours_known = True
    item.opening_hours.special_hours = [SpecialHours(
        date=date(2026, 11, 16), open="23:00", close="01:15", is_closed=False)]
    day = date(2026, 11, 17)
    assert availability(item, day, (0, 90), 75) == "AVAILABLE"
    assert opening_windows(item.opening_hours, day) == [(0, 75)]
    assert availability(item, day, (0, 90), 76) == "UNAVAILABLE"


@pytest.mark.parametrize("scope,amount", [("whole_trip", 100_002), ("group_per_day", 33_334),
                                         ("per_person", 33_334)])
@pytest.mark.parametrize("extra,overrun", [(0, False), (1, True)])
def test_exact_budget_boundary_after_group_conversion(snapshot, scope, amount, extra, overrun):
    item = place("required", must=True)
    data = input_for(item, amount=amount, scope=scope)
    data.price_selections[item.place_id] = PriceSelection(service_scope="admission", conditions_confirmed=True,
                                                          calculation_inputs={"actual_attendees": 3})
    evaluation, handoff = run(snapshot, data, [price_row(item, 100_002 + extra, unit=Unit.GROUP_VISIT)])
    cost = evaluation.required_cost
    assert cost.known_min_vnd == (Fraction(100_002 + extra, 3) if scope == "per_person" else 100_002 + extra)
    assert ("must_visit_minimum_above_allowed_budget" in handoff.conflicts) == overrun
    assert PlanningHandoff.model_validate_json(handoff.model_dump_json()) == handoff


def test_group_cap_does_not_drop_remainder_and_applies_overrun(snapshot):
    item = place("required", must=True)
    data = input_for(item, amount=100_000)
    data.price_selections[item.place_id] = PriceSelection(service_scope="admission", conditions_confirmed=True,
                                                          calculation_inputs={"actual_attendees": 3})
    exact, handoff = run(snapshot, data, [price_row(item, 100_000, 100_001, unit=Unit.GROUP_VISIT)])
    assert exact.trip_budget.total_per_person == 33_333
    assert exact.required_cost.status == "OVERRUN_RISK"
    assert not handoff.conflicts
    data.request.budget.max_overrun_percent = 1
    allowed, _ = run(snapshot, data, [price_row(item, 101_000, unit=Unit.GROUP_VISIT)])
    assert allowed.required_cost.status == "NO_KNOWN_OVERRUN"


def test_estimated_minimum_above_cap_is_risk_not_certain_conflict(snapshot):
    item = place("required", must=True)
    data = input_for(item, adults=1)
    row = price_row(item, 110_000, 120_000)
    row.price["agent_c_budget"]["default_rate"]["price_status"] = "ESTIMATED"
    evaluation, handoff = run(snapshot, data, [row])
    assert evaluation.required_cost.known_min_vnd == 110_000
    assert evaluation.required_cost.confirmed_min_vnd == 0
    assert evaluation.required_cost.status == "OVERRUN_RISK"
    assert "required_cost_overrun_risk:required" in handoff.warnings
    assert not handoff.conflicts


def test_must_visit_minimum_keeps_its_currency_basis_when_group_budget_is_missing(snapshot):
    item = place("required", must=True)
    data = input_for(item, amount=None)
    result, _ = run(snapshot, data, [price_row(item, 20_000)])
    assert result.required_cost.basis == "GROUP"
    assert result.required_cost.known_min_vnd == 60_000
    assert result.trip_budget.known_must_visit_min_per_person == 20_000
    assert result.required_cost.status == "INCOMPLETE"


def test_budget_guidance_separates_spending_profile_and_role_supply(snapshot):
    free, paid = place("free"), place("paid")
    data = input_for(free, paid, amount=100_000, adults=2, nights=0)
    free_row = price_row(free, 0)
    free_row.price["agent_c_budget"]["default_rate"]["price_status"] = "VERIFIED_FREE"
    rows = [free_row, price_row(paid, 5_000)]
    standard, handoff = run(snapshot, data, rows)
    guidance = handoff.budget_evaluation.trip_budget.guidance
    assert guidance.profile == "utilization"
    assert guidance.target_group_vnd.model_dump() == {"min": 90_000, "max": 100_000}
    assert guidance.category_reference_per_person_vnd == {"attraction_tickets": 50_000}
    museum = next(role for role in guidance.roles if role.role == "museum")
    assert museum.below_band + museum.within_band + museum.above_band == 2
    standard_scores = {item.place_id: item.budget_score for item in standard.places}
    assert standard_scores["free"] >= standard_scores["paid"]

    data.request.budget.preferences = {"spending_style": "economical"}
    economical, _ = run(snapshot, data, rows)
    scores = {item.place_id: item.budget_score for item in economical.places}
    assert scores["free"] == standard_scores["free"]
    assert scores["paid"] < standard_scores["paid"]
    assert economical.trip_budget.guidance.target_group_vnd.min == 0

    data.request.budget.amount = None
    unknown, _ = run(snapshot, data, rows)
    assert unknown.trip_budget.guidance.target_group_vnd is None
    assert all(item.budget_score is None for item in unknown.places)


@pytest.mark.parametrize("nights", [None, 1])
def test_model_cannot_change_lodging_nights_after_price_resolution(snapshot, nights):
    hotel = place("hotel", "hotel", must=True)
    data = input_for(hotel, includes=("accommodation",), nights=nights)
    data.price_selections["hotel"] = PriceSelection(service_scope="lodging_night", conditions_confirmed=True,
                                                    room_occupancies=(2, 1))
    rows = [price_row(hotel, 40_000, scope="lodging_night", unit=Unit.ROOM_NIGHT)]
    before, _ = run(snapshot, data, rows)
    proposal = before.trip_budget.preference.model_dump(mode="json")
    proposal["lodging_nights"] = 0
    provider = MockLLMAdapter([{"kind": "final", "output": proposal}])
    after, _ = run(snapshot, data, rows, provider)
    expected = 2 if nights is None else nights
    assert after.trip_budget.preference.lodging_nights == after.trip_budget.demand_counts["night"] == expected
    assert after.required_cost.known_min_vnd == expected * 80_000
    assert after.places[0].price_min == before.places[0].price_min
    assert after.llm_attempts[0].output_accepted is False


@pytest.mark.parametrize("mode,code", [("none", "MISSING_CANDIDATES"), ("closed", "CANDIDATES_UNAVAILABLE"),
                                        ("unknown", "PRICE_UNAVAILABLE"), ("expensive", "ABOVE_REFERENCE")])
def test_required_meal_distinguishes_absence_hours_price_and_reference(snapshot, mode, code):
    meal = place("meal", "restaurant")
    data = input_for(*([] if mode == "none" else [meal]), includes=("food",), nights=0)
    day = data.time_constraints.days[0]
    day.meal_windows = [MealWindow(type="lunch", start="11:30", end="13:00", duration_minutes=40, required=True)]
    if mode == "closed":
        meal.opening_hours.special_hours = [SpecialHours(date=day.date, open=None, close=None, is_closed=True)]
    rows = [price_row(meal, 100_000, scope="main_dish_meal", unit=Unit.MEAL)] if mode == "expensive" else []
    evaluation, handoff = run(snapshot, data, rows)
    diagnostic = next(d for d in evaluation.diagnostics if d.date == day.date and d.role == "lunch" and d.code == code)
    assert diagnostic.required and diagnostic.window_minutes == (690, 780)
    assert (diagnostic in handoff.diagnostics) and not handoff.conflicts
    assert (handoff.readiness == "INSUFFICIENT_DATA") == (mode != "expensive")


def test_room_shortage_blocks_and_same_hotel_can_cover_multiple_nights(snapshot):
    hotel = place("hotel", "hotel")
    data = input_for(hotel, includes=("accommodation",))
    rows = [price_row(hotel, 20_000, scope="lodging_night", unit=Unit.NIGHT)]
    _, booked = run(snapshot, data, rows)
    assert not booked.blockers
    data.request.destination.avoid_places = ["hotel"]
    _, absent = run(snapshot, data, rows)
    gaps = [d for d in absent.diagnostics if d.role == "night" and d.code == "CANDIDATES_UNAVAILABLE"]
    assert len(gaps) == 2 and all(d.severity == "BLOCKER" for d in gaps)


def test_must_visit_resolutions_keep_request_standalone_and_user_requested_sources(snapshot):
    named = place("named")
    direct = place("direct")
    user = place("source", must=True)
    data = input_for(named, direct, user)
    data.request.destination.must_visit = ["named", "missing-name"]
    data.must_visit_place_ids = ["direct", "missing-id"]
    result, handoff = run(snapshot, data)
    assert result.must_visit_place_ids == handoff.must_visit_place_ids == ["direct", "named", "source"]
    assert result.must_visit_resolutions == handoff.must_visit_resolutions
    assert result.unresolved_must_visit == handoff.unresolved_must_visit == ["missing-name", "missing-id"]
    assert set(handoff.conflicts) == {"unresolved_must_visit:missing-name", "unresolved_must_visit:missing-id"}


@pytest.mark.parametrize("bad", ["tariff_type", "tariff_object", "formula_container", "formula_inputs", "formula_tiers"])
def test_malformed_price_is_isolated_and_never_asks_llm_to_replace_it(snapshot, bad):
    broken, good = (place(key) for key in ("broken", "working"))
    data = input_for(broken, good)
    row = price_row(broken)
    resolution = row.price["agent_c_budget"]["resolution"]
    if bad == "tariff_type":
        resolution["conditional_rates"] = "not a list"
    elif bad == "tariff_object":
        resolution["conditional_rates"] = [{"currency": "VND", "price_status": []}]
    elif bad == "formula_container":
        resolution["calculation"] = []
    else:
        resolution["calculation"] = {
            "operation": "DIVIDE_TIER_AMOUNT", "output_unit": Unit.VISIT, "divisor_input": "riders",
            "required_inputs": ["riders"] if bad == "formula_inputs" else ["riders", "service_kind", "tariff_confirmed"],
            "guards": ["Scope"], "source_urls": ["https://example.com/tariff"],
            "tiers": [{"min_riders": 1, "max_riders": 3, "boat_total_vnd": 80_000},
                      {"min_riders": 3, "max_riders": 4, "boat_total_vnd": 100_000}],
        }
    result, _ = run(snapshot, data, [row, price_row(good)])
    prices = {p.place_id: p for p in result.places}
    assert prices["working"].price_source == "SUPABASE" and prices["working"].budget_score is not None
    expected = "published_tariff_invalid" if bad.startswith("tariff") else "published_calculation_invalid"
    assert prices["broken"].price_min is None and expected in prices["broken"].warnings
    assert result.llm_calls["price_estimation"] == 0


def test_coverage_uses_daily_hours_and_matches_distinct_visits(snapshot):
    museum = place("museum")
    data = input_for(museum)
    day = data.time_constraints.days[0]
    museum.opening_hours.weekly_schedule = [
        WeeklyHours(weekday=d.date.isoweekday(), open="09:00", close="18:00", is_closed=False)
        for d in data.time_constraints.days
    ]
    museum.opening_hours.special_hours = [SpecialHours(date=day.date, open="00:00", close="01:00", is_closed=False)]
    result, _ = run(snapshot, data, [price_row(museum)])
    gaps = [d for d in result.diagnostics if d.role == "museum" and d.missing_slots]
    assert sum(d.missing_slots for d in gaps) == result.trip_budget.demand_counts["museum"] - 1
    assert any(d.date == day.date and d.code == "CANDIDATES_UNAVAILABLE" for d in gaps)
    assert match_distinct([["a", "b"], ["a"]]) == {0: "b", 1: "a"}


def test_strategy_uses_provider_only_for_effective_roles_and_records_usage(snapshot):
    meal, cafe = place("meal", "restaurant"), place("cafe", "cafe")
    data = input_for(meal, cafe, includes=("food",))
    rows = [price_row(meal, scope="main_dish_meal", unit=Unit.MEAL), price_row(cafe, scope="cafe_visit", unit=Unit.DRINK)]
    baseline, _ = run(snapshot, data, rows)
    proposal = baseline.trip_budget.preference.model_dump(mode="json")
    for day in proposal["days"]:
        day.update(meals=[], cafe=0)
    proposal["days"][0].update(meals=["lunch"], cafe=1)

    class Provider:
        async def respond(self, request):
            payload = request.messages[-1]["content"]
            if "locked_priorities" in payload:
                output = proposal
            else:
                assert [item["role"] for item in payload["roles"]] == ["lunch", "cafe"]
                output = {"weights": [{"role": "lunch", "weight": 3, "reasoning": "Meal"},
                                      {"role": "cafe", "weight": 1, "reasoning": "Drink"}]}
            return LLMResponse(kind="final", output=output, token_usage={"total_tokens": 12})

    result, _ = run(snapshot, data, rows, Provider())
    assert result.llm_calls == {"price_estimation": 0, "budget_preferences": 1, "spending_strategy": 1}
    assert [attempt.task for attempt in result.llm_attempts] == ["budget_preferences", "spending_strategy"]
    assert all(a.attempt == 1 and a.outcome == "SUCCESS" and a.latency_ms >= 0 and
               a.token_usage["total_tokens"] == 12 for a in result.llm_attempts)
    amounts = {r.role: r.reference_budget for r in result.trip_budget.references if r.group == Group.FOOD}
    assert amounts == {"lunch": 24_999, "cafe": 8_333}

    proposal["days"][0]["cafe"] = 0
    single, _ = run(snapshot, data, rows, Provider())
    assert single.llm_calls["spending_strategy"] == 0
    assert single.trip_budget.references[0].reference_budget == 33_333
