import asyncio
from datetime import date, datetime
import json
from unittest.mock import AsyncMock, Mock

import pytest

from ai.agents.recommendation.agent import classifier_constraints
from ai.workflows.planning.dependency_invalidation import planner_projection, recommendation_projection
from ai.workflows.planning.graph_workflow import LangGraphOrchestrator
from ai.workflows.planning.mock_workflow import fixture, mock_components
from ai.workflows.request_updates import Change, RequestPatch, apply_changes
from ai.planning.constraint_planner import ConstraintPlanningError, DeterministicConstraintPlanner, PlannerDefaults
from ai.planning.meal_requirements import MEAL_POLICY
from ai.planning.price_limits import check_price_limit
from ai.planning.requirement_intent import normalize_requirement_intent, unresolved_requirements
from shared.contracts import MealRequirement, PriceLimit, PlanningInput, RoomRequirement, Travelers, TripRequest


PROVENANCE = {"source": "user", "evidence": "Book the specified service"}


@pytest.mark.parametrize("description,nights,typed,expected", [
    ("3 rooms for 1 night", 1, None, 3),
    ("Khách sạn 3 phòng trong 1 đêm", 1, 3, 3),
    ("3 rooms for 1 night", 1, 2, None),
    ("3 rooms for 1 night", 2, None, None),
    ("3 rooms", 1, None, None),
    ("3 rooms for 1 night", None, None, None),
])
def test_legacy_room_requirements(description, nights, typed, expected):
    request = TripRequest.model_validate(fixture("trip_request"))
    request.travelers.adults = 3
    request.trip.lodging_required = True
    request.trip.lodging_nights = nights
    if typed:
        request.trip.room_requirement = RoomRequirement(room_count=typed)
    payload = request.model_dump(mode="json")
    payload["additional_constraints"] = [
        {"type": "lodging_requirement", "description": description, "is_hard": True},
    ]
    request = TripRequest.model_validate(payload)
    normalized = normalize_requirement_intent(request)
    if expected:
        assert normalized.trip.room_requirement.room_count == expected
        assert unresolved_requirements(normalized) is None
    else:
        assert unresolved_requirements(normalized) == "lodging_requirement_needs_clarification"
        budget = Mock(evaluate=AsyncMock(side_effect=AssertionError("Unresolved lodging reached Agent C")))
        graph = LangGraphOrchestrator(mock_components(), defaults=fixture("planner_defaults"),
                                      budget_agent=budget, interactions_enabled=True, execute_handoff=True)
        turn = asyncio.run(graph.run_turn(normalized, current_date=date(2026, 11, 4)))
        run = turn.run
        if normalized.trip.room_requirement is None:
            assert run.state.status == "clarifying"
            question, = run.pending_questions
            assert question.kind == "trip_request" and question.question_id and question.episode_id
            assert "trip.room_requirement" in question.fields
            assert ("trip.lodging_nights" in question.fields) == (nights is None)
        else:
            assert run.state.status == "awaiting_relaxation"
            assert "số phòng" in run.explanation
        assert "số phòng" in turn.reply
        assert "budget_module" not in run.outputs
        assert run.final_result is None
        budget.evaluate.assert_not_awaited()


@pytest.mark.parametrize("maximum,status,unit,sources,expected", [
    (20000, "DOCUMENTED_PRICE", "VND_PER_PERSON_VISIT", True, "MET"),
    (35000, "ESTIMATED", "VND_PER_PERSON_VISIT", True, "MET"),
    (35001, "VERIFIED_PRICE", "VND_PER_PERSON_VISIT", True, "ABOVE_LIMIT"),
    (40000, "ESTIMATED", "VND_PER_PERSON_VISIT", True, "ABOVE_LIMIT"),
    (None, "UNKNOWN", None, False, "UNKNOWN"),
    (20000, "ESTIMATED", "VND_PER_GROUP_VISIT", True, "INCOMPATIBLE_UNIT"),
    (20000, "ESTIMATED", "VND_PER_PERSON_VISIT", False, "INSUFFICIENT_EVIDENCE"),
    (0, "VERIFIED_FREE", "VND_FREE", True, "MET"),
])
def test_price_limits_compare_the_original_charge(maximum, status, unit, sources, expected):
    cap = PriceLimit(id="cap", taxonomy="museum", service_scope="admission", amount=35000, currency="VND",
                     unit="VND_PER_PERSON_VISIT", quantifier="at_least", is_hard=True, provenance=PROVENANCE)
    evidence = {"price_min": 0 if maximum is not None else None, "price_unit": "VND_PER_PERSON_VISIT",
                "charge_scope": "admission", "charge_unit": unit, "price_source": "SUPABASE",
                "source_urls": ["https://example.com/admission"] if sources else []}
    assert check_price_limit(cap, evidence, currency="VND", status=status, maximum=maximum,
                             booking_max=None) == expected


def test_legacy_price_constraint_requires_quantifier_and_leaves_classifier():
    payload = fixture("trip_request")
    text = "Bắt buộc có ít nhất một bảo tàng với giá vé tối đa 35.000 VND mỗi người."
    payload["meta"]["raw_prompt"] = text
    payload["additional_constraints"] = [
        {"type": "attraction_ticket_price_cap", "description": "Giá vé bảo tàng tối đa 35.000 VND mỗi người",
         "is_hard": True},
        {"type": "accessibility", "description": "Step-free access", "is_hard": True},
    ]
    old = TripRequest.model_validate(payload)
    assert unresolved_requirements(old) == "price_limit_needs_clarification"
    current = normalize_requirement_intent(old)
    assert current.price_limits[0].amount == 35000
    assert current.price_limits[0].provenance.evidence.rstrip(".") == text.rstrip(".")
    assert classifier_constraints(current) == {"Step-free access"}
    assert unresolved_requirements(current) is None
    assert recommendation_projection(old, None, None) != recommendation_projection(current, None, None)


def test_meal_projection_uses_trip_boundaries_and_keeps_legacy_empty_windows():
    payload = fixture("trip_request")
    payload["trip"]["end_date"] = payload["trip"]["start_date"]
    payload["trip"]["duration_days"] = 1
    payload["trip"].update(lodging_required=False, lodging_nights=None)
    payload["daily_preferences"] = payload["daily_preferences"][:1]
    payload["daily_preferences"][0].update(day=1, activity_start="08:00", activity_end="15:00", return_by=None)
    payload["meta"]["field_sources"].update({"daily_preferences.0.activity_start": "user",
                                             "daily_preferences.0.activity_end": "user"})
    request = TripRequest.model_validate(payload)
    defaults = PlannerDefaults.model_validate(fixture("planner_defaults"))
    planner = DeterministicConstraintPlanner()
    assert not planner.plan(request, defaults).days[0].meal_windows
    meal = MealRequirement(role="lunch", place_reference="Cafe test", first_day=1, is_hard=True,
                           provenance=PROVENANCE)
    revised = request.model_copy(update={"meal_requirements": [meal]})
    assert planner_projection(request, None, defaults) != planner_projection(revised, None, defaults)
    assert [m.type for m in planner.plan(revised, defaults).days[0].meal_windows] == ["lunch"]
    departure = revised.trip.departure
    departure.datetime = datetime.fromisoformat(f"{revised.trip.start_date}T11:39:00+07:00")
    with pytest.raises(ConstraintPlanningError, match="required lunch"):
        planner.plan(revised, defaults)


@pytest.mark.parametrize("arrival, departure, expected", [
    ("07:00", "21:00", ["breakfast", "lunch", "dinner"]),
    ("10:00", "21:00", ["lunch", "dinner"]),
    ("15:00", "20:00", ["dinner"]),
    ("07:00", "10:30", ["breakfast"]),
    ("07:00", "16:00", ["breakfast", "lunch"]),
    ("14:00", "16:00", []),
])
def test_default_meals_follow_the_actual_trip_window(arrival, departure, expected):
    request = TripRequest.model_validate(fixture("trip_request"))
    request.trip.end_date = request.trip.start_date
    request.trip.duration_days = 1
    request.daily_preferences = []
    request.trip.arrival.datetime = datetime.fromisoformat(f"{request.trip.start_date}T{arrival}:00+07:00")
    request.trip.departure.datetime = datetime.fromisoformat(f"{request.trip.start_date}T{departure}:00+07:00")
    request.meta.field_sources.update({"trip.arrival.datetime": "user", "trip.departure.datetime": "user"})
    defaults = PlannerDefaults.model_validate(fixture("planner_defaults"))
    defaults.activity_start = "08:00"
    defaults.meal_windows = list(MEAL_POLICY.values())
    day, = DeterministicConstraintPlanner().plan(request, defaults).days
    assert [meal.type for meal in day.meal_windows] == expected
    assert all(arrival <= meal.start < meal.end <= departure for meal in day.meal_windows)


def test_omitted_meals_only_remove_the_requested_day_and_role():
    request = TripRequest.model_validate(fixture("trip_request"))
    request.daily_preferences = []
    request = apply_changes(request, RequestPatch(changes=[Change(
        path="omitted_meals", decision="SPECIFIED", value_json='[{"day": 1, "role": "lunch"}]',
    )]), model_patch=True)
    defaults = PlannerDefaults.model_validate(fixture("planner_defaults"))
    defaults.meal_windows = list(MEAL_POLICY.values())
    times = DeterministicConstraintPlanner().plan(request, defaults)
    assert times.authoritative_meal_windows
    assert [meal.type for meal in times.days[0].meal_windows] == ["breakfast", "dinner"]
    assert [meal.type for meal in times.days[1].meal_windows] == ["breakfast", "lunch", "dinner"]


def test_parser_revision_replaces_role_day_and_price_without_losing_target():
    original = TripRequest.model_validate(fixture("trip_request"))
    cap = {"id": "ticket-cap", "taxonomy": "museum", "service_scope": "admission", "amount": 35000,
           "currency": "VND", "unit": "VND_PER_PERSON_VISIT", "quantifier": "at_least",
           "is_hard": True, "provenance": PROVENANCE}
    meal = {"role": "lunch", "first_day": 1, "place_reference": "Cafe test", "is_hard": True,
            "provenance": PROVENANCE}

    def changes(price, food):
        return RequestPatch(changes=[
            Change(path="price_limits", decision="SPECIFIED", value_json=json.dumps(price)),
            Change(path="meal_requirements", decision="SPECIFIED", value_json=json.dumps(food)),
        ])

    saved = apply_changes(original, changes([cap], [meal]))
    resumed = TripRequest.model_validate_json(saved.model_dump_json())
    revised = apply_changes(resumed, changes([cap | {"amount": 20000}], [meal | {"role": "dinner", "first_day": 2}]))
    assert revised.price_limits[0].amount == 20000 and revised.price_limits[0].id == "ticket-cap"
    assert revised.meal_requirements[0].applies_on(2) and not revised.meal_requirements[0].applies_on(1)
    assert revised.meal_requirements[0].place_reference == "Cafe test"
    assert revised.meal_requirements[0].role == "dinner"
    cleared = apply_changes(revised, changes([], []))
    assert not cleared.price_limits and not cleared.meal_requirements


def test_nested_hard_meal_cannot_be_dropped_at_execution_boundary():
    from ai.planning.engine import CPSATPlanningEngine
    from ai.planning.validator import ItineraryValidator

    payload = fixture("planning_input")
    meal = {"role": "lunch", "place_reference": "Absent restaurant", "first_day": 1,
            "is_hard": True, "provenance": PROVENANCE}
    original = PlanningInput.model_validate(payload)
    itinerary = CPSATPlanningEngine().solve(original).itinerary
    payload["time_constraints"]["meal_requirements"] = [meal]
    with pytest.raises(ValueError, match="meal requirements differ"):
        PlanningInput.model_validate(payload)
    original.time_constraints.meal_requirements = [MealRequirement.model_validate(meal)]
    with pytest.raises(ValueError, match="meal requirements differ"):
        CPSATPlanningEngine().solve(original)
    with pytest.raises(ValueError, match="meal requirements differ"):
        ItineraryValidator().check(itinerary, original)
    payload["meal_requirements"] = [meal]
    bound = PlanningInput.model_validate(payload)
    assert CPSATPlanningEngine().solve(bound).native_status == "INFEASIBLE"


@pytest.mark.parametrize("fields", [
    {"scope": "per_person_per_day"}, {"scope": "bogus"}, {"currency": "USD"}, {"flexibility": "bogus"},
])
def test_solver_budget_is_group_trip_vnd(fields):
    payload = fixture("planning_input")
    payload["budget"].update(fields)
    with pytest.raises(ValueError):
        PlanningInput.model_validate(payload)


def test_unknown_path_cannot_partially_apply_a_patch():
    original = TripRequest.model_validate(fixture("trip_request"))
    changes = RequestPatch(changes=[
        Change(path="budget.amount", value_json="123000", decision="SPECIFIED"),
        Change(path="meal_requirments", value_json="[]", decision="SPECIFIED"),
    ])
    with pytest.raises(ValueError, match="Unknown request path"):
        apply_changes(original, changes)
    assert original.budget.amount != 123000


def test_explicit_clear_suppresses_legacy_prompt_after_reload():
    payload = fixture("trip_request")
    payload["meta"]["raw_prompt"] = "You must eat lunch at Old Restaurant"
    payload["meta"]["field_sources"]["meal_requirements"] = "user"
    payload["meal_requirements"] = []
    request = TripRequest.model_validate(payload)
    restored = TripRequest.model_validate_json(request.model_dump_json())
    assert not normalize_requirement_intent(restored).meal_requirements
    assert unresolved_requirements(restored) is None
    new_prompt = "You must eat lunch at New Restaurant"
    revised = normalize_requirement_intent(restored, new_prompt)
    revised.meta.raw_prompt = new_prompt
    assert unresolved_requirements(revised) == "meal_requirement_needs_clarification"


@pytest.mark.parametrize("ages,children", [([200], 1), ([5], 0)])
def test_inconsistent_child_ages_rejected(ages, children):
    with pytest.raises(ValueError):
        Travelers(adults=2, children=children, children_ages=ages)


def test_contract_version_rejects_unknown_minor():
    payload = fixture("planning_input")
    payload["schema_version"] = "1.999"
    with pytest.raises(ValueError):
        PlanningInput.model_validate(payload)
