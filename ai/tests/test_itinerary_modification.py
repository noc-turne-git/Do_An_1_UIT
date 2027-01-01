"""Edits of an accepted itinerary, from the chat tool down to the solver and the validator."""
import asyncio
from datetime import date
from unittest.mock import AsyncMock

import httpx
import pytest
from pydantic import ValidationError

from ai.agents.recommendation.agent import RecommendationResult
from ai.planning.solvers.cp_sat import explain_conflict
from ai.planning.validator import ItineraryValidator
from ai.schemas.interaction_contracts import InitialRecommendationResult, RecommendationIssue, ReferenceEvidence
from ai.schemas.itinerary_edits import EditInstructions
from ai.schemas.trip_tools import PlanTripArgs
from ai.tools.travel_information import TravelInformationTool
from ai.workflows.planning.graph_workflow import GraphRun
from ai.workflows.planning.itinerary_edit import accepted_itinerary, conflict_explanation
from ai.workflows.planning.mock_workflow import fixture
from orchestrator_support import change, chat, finish, planning_call
from shared.contracts import PlanningInput, RecommendationReport, TimeConstraints, TripRequest, VisitRequirement
from test_planning_handoff import build, candidate, evaluated, graph_data  # noqa: F401
from test_travel_information import forecast, weather

TODAY = date(2026, 11, 4)
FACT = {"source": "user", "evidence": "user text"}
MODIFY = "itinerary_modification"


def venue(name, *, food=False, cafe=False, offset=0, score=1.0, minutes=60, opens=None):
    place = candidate(name, score)
    payload = place.model_dump(mode="json")
    payload["location"].update(latitude=11.94 + offset * .002, longitude=108.44 + offset * .002)
    payload["visit_duration"].update(min_minutes=min(30, minutes), typical_minutes=minutes, max_minutes=max(120, minutes))
    payload["always_open"] = opens is None
    if opens:
        payload["hours_known"] = True
        payload["opening_hours"] = {"timezone": "Asia/Ho_Chi_Minh", "special_hours": [], "weekly_schedule": [
            {"weekday": day, "open": opens[0], "close": opens[1], "is_closed": False} for day in range(1, 8)]}
    if food:
        payload.update(category="restaurant", types=["restaurant"], primary_taxonomy="restaurant")
    elif cafe:
        payload.update(category="cafe", types=["cafe"], taxonomy_tags=["cafe"])
    else:
        payload.update(category="museum", types=["museum"], primary_taxonomy="museum")
    return type(place).model_validate(payload)


CATALOG = {place.place_id: place for place in [
    venue("Museum A", offset=1, score=1.05), venue("Museum B", offset=2, score=1.04),
    venue("Museum C", offset=3, score=1.03), venue("Museum D", offset=4, score=1.02),
    venue("Morning Gallery", offset=5, score=.6, opens=("08:00", "11:00")),
    venue("Hidden Museum", offset=6, score=.5),
    venue("Diner A", food=True, offset=1), venue("Diner B", food=True, offset=2), venue("Diner C", food=True, offset=3),
    venue("Diner D", food=True, offset=4),
]}


@pytest.fixture
def trip(graph_data):  # noqa: F811
    """A three-day trip whose agents are fakes and whose solver, validator and graph are real."""
    components, budget = graph_data
    report = RecommendationReport(exhausted=True, request_count=1, request_limit=2, pool_size=9,
                                  quotas={"food": 9}, exhausted_groups=[], warnings=[])

    async def find(request, *_args, **_kwargs):
        avoid = set(request.destination.avoid_places)
        wanted = {*request.destination.must_visit, *(r.place_reference for r in request.visit_requirements)}
        places = [p for key, p in CATALOG.items() if key not in avoid and (key != "Hidden Museum" or key in wanted)]
        return RecommendationResult(places, report)

    components.place_agent.find = AsyncMock(side_effect=find)
    windows = fixture("time_constraints")
    for number, day in enumerate(windows["days"]):
        day["preferences"] = []
        day["activity_window"] = {"start": {"value": "08:00", "is_hard": True}, "end": {"value": "21:00", "is_hard": True}}
        day["target_activity_count"] = {"min": {"value": 0, "is_hard": False}, "target": {"value": 2, "is_hard": False},
                                        "max": {"value": 6, "is_hard": True}}
        day["rest_minutes"] = {"value": 0, "is_hard": False}
        day["meal_windows"] = [{"type": "dinner", "start": "18:00", "end": "20:30", "duration_minutes": 45, "required": False}]
        if number == 2:
            day["meal_windows"] = []
    components.constraint_planner.build = AsyncMock(return_value=TimeConstraints.model_validate(windows))
    evaluate = budget.evaluate.side_effect

    async def evaluate_pool(data):
        output = await evaluate(data)
        output.places = [evaluated(p, {"dinner": 80}) if p.category == "restaurant" else
                         evaluated(p, {"visit": 80}, group="SIGHTSEEING") for p in data.places]
        output.trip_budget.known_must_visit_min_per_person = 0
        return output

    budget.evaluate = AsyncMock(side_effect=evaluate_pool)
    request = TripRequest.model_validate(fixture("trip_request"))
    request.trip.lodging_required = False
    request.budget.includes = ["food", "attraction_tickets"]
    request.daily_preferences = []
    graph = build(graph_data, execute_handoff=True, interactions_enabled=True)
    run = asyncio.run(graph.run_turn(request, current_date=TODAY)).run
    assert run.planning_outcome == "completed", run.explanation
    return graph, components, budget, run


@pytest.fixture(autouse=True)
def short_solves(monkeypatch):
    from ai.planning import configuration
    from shared.contracts import SolverConfig

    monkeypatch.setattr(configuration, "chat_solver_config",
                        lambda: SolverConfig(time_limit_seconds=4, num_workers=4, random_seed=42, max_retries=0))


def slots(run):
    return {(day.day, a.place_id): a for day in run.final_result.days for a in day.activities}


def visits(run, day=None):
    return [(number, place) for (number, place), a in slots(run).items() if a.kind == "visit" and day in (None, number)]


def edit(graph, run, text="edit", keep=(), replace=(), **updates):
    """Apply typed request changes the way the service does, then run the edit."""
    request = run.outputs["request_parser"].model_copy(deep=True)
    for path, value in updates.items():
        owner, _, name = path.partition("__")
        setattr(getattr(request, owner) if name else request, name or owner, value)
    request.meta.raw_prompt = text
    instructions = EditInstructions(keep=list(keep), replace=list(replace)) if keep or replace else None
    return asyncio.run(graph.run_turn(TripRequest.model_validate(request.model_dump()), current_date=TODAY, previous=run,
                                      answer_raw=text, from_chat=True, requested_action=MODIFY,
                                      edit_instructions=instructions))


def visit(name=None, *, hard=True, **fields):
    return VisitRequirement(place_reference=name, is_hard=hard, provenance=FACT, **fields)


def assert_restored(turn, before):
    run = turn.run
    assert turn.edit_failure is not None and turn.reply
    assert run.edit is None and run.state.status == "completed" and run.planning_outcome == "completed"
    assert run.final_result == before.final_result and run.outputs == before.outputs
    assert run.solver_input == before.solver_input
    assert run.state.artifacts == before.state.artifacts
    assert run.interaction.input_revision == before.interaction.input_revision
    assert GraphRun.model_validate_json(run.model_dump_json()) == run


# Contracts

@pytest.mark.parametrize("fields", [
    {}, {"place_reference": "A", "taxonomy": "museum"}, {"taxonomy": "hotel"}, {"taxonomy": "museum", "duration_minutes": 60},
    {"place_reference": "A", "minimum_count": 2}, {"place_reference": "A", "earliest_start": "10:00", "latest_start": "09:00"},
    {"place_reference": "A", "earliest_start": "10:00", "latest_end": "10:00"}, {"place_reference": "A", "day": 0},
])
def test_invalid_visit_requirements_are_rejected(fields):
    with pytest.raises(ValidationError):
        VisitRequirement(**fields, is_hard=True, provenance=FACT)


def test_request_rejects_contradictory_durations_and_unknown_days():
    payload = fixture("trip_request")
    first = visit("A", duration_minutes=60).model_dump(mode="json")
    for extra in ([visit("A", duration_minutes=90)], [visit("A", day=4)]):
        with pytest.raises(ValidationError):
            TripRequest.model_validate(payload | {"visit_requirements": [first, *(i.model_dump(mode="json") for i in extra)]})


def test_requests_without_visit_requirements_keep_their_serialized_form():
    payload = TripRequest.model_validate(fixture("trip_request")).model_dump(mode="json")
    assert "visit_requirements" not in payload


@pytest.mark.parametrize("arguments", [
    {"action": "itinerary_planning", "keep": [{"day": 1}]},
    {"action": MODIFY, "keep": [{}]}, {"action": MODIFY, "keep": [{"lodging": True, "day": 1}]},
    {"action": MODIFY, "replace": [{"place_reference": "A", "with_place_reference": "B", "with_taxonomy": "museum"}]},
])
def test_edit_operations_are_checked_by_the_tool_schema(arguments):
    with pytest.raises(ValidationError):
        PlanTripArgs(changes=[], **arguments)


# Successful edits

def test_new_plan_enforces_visit_requirements_without_a_baseline(trip):
    graph, _, _, first = trip
    request = first.outputs["request_parser"].model_copy(deep=True)
    request.visit_requirements = [visit("Museum D", day=3, time_slot="afternoon", duration_minutes=95)]
    run = asyncio.run(graph.run_turn(request, current_date=TODAY)).run
    assert run.planning_outcome == "completed", run.explanation
    activity = slots(run)[3, "Museum D"]
    assert "12:00" <= activity.start_time < "18:00"
    minutes = [int(t[:2]) * 60 + int(t[3:]) for t in (activity.start_time, activity.departure_time)]
    assert minutes[1] - minutes[0] == 95
    assert run.solver_input.baseline is None


def test_moving_a_visit_keeps_the_rest_and_skips_both_agents(trip):
    graph, components, budget, before = trip
    day, name = visits(before)[0]
    target = 3 if day != 3 else 1
    calls = components.place_agent.find.await_count, budget.evaluate.await_count
    turn = edit(graph, before, visit_requirements=[visit(name, day=target, time_slot="morning")])
    after = turn.run
    assert after.planning_outcome == "completed", after.explanation
    assert (components.place_agent.find.await_count, budget.evaluate.await_count) == calls
    assert slots(after)[target, name].start_time < "12:00"
    unchanged = {key for key in visits(before) if key != (day, name)}
    assert unchanged <= set(visits(after))
    assert after.edit is None and turn.edit_failure is None


def test_removing_a_place_only_changes_that_place(trip):
    graph, components, _, before = trip
    day, name = visits(before)[0]
    calls = components.place_agent.find.await_count
    after = edit(graph, before, destination__avoid_places=[name]).run
    assert after.planning_outcome == "completed", after.explanation
    assert set(visits(after)) == set(visits(before)) - {(day, name)}
    assert components.place_agent.find.await_count == calls


def test_edit_solves_never_enable_repair_hint(trip, monkeypatch):
    # OR-Tools 9.15 can abort the whole process when it is on with several workers.
    from ortools.sat.python import cp_model

    graph, _, _, before = trip
    solve, used = cp_model.CpSolver.solve, []

    def record(self, *args, **kwargs):
        used.append(self.parameters.repair_hint)
        return solve(self, *args, **kwargs)

    monkeypatch.setattr(cp_model.CpSolver, "solve", record)
    after = edit(graph, before, destination__avoid_places=[visits(before)[0][1]]).run
    assert after.planning_outcome == "completed", after.explanation
    assert len(used) >= 2 and not any(used)


def test_adding_a_place_outside_the_pool_searches_for_it(trip):
    graph, components, _, before = trip
    calls = components.place_agent.find.await_count
    after = edit(graph, before, visit_requirements=[visit("Hidden Museum", day=2)]).run
    assert after.planning_outcome == "completed", after.explanation
    assert (2, "Hidden Museum") in slots(after)
    assert set(visits(before)) <= set(visits(after))
    assert components.place_agent.find.await_count == calls + 1


def test_accepted_places_survive_a_search_that_no_longer_returns_them(trip):
    graph, components, _, before = trip
    find = components.place_agent.find.side_effect
    kept = {name for _, name in visits(before)}

    async def without_accepted(request, *args, **kwargs):
        result = await find(request, *args, **kwargs)
        return RecommendationResult([p for p in result if p.place_id not in kept], result.report)

    components.place_agent.find.side_effect = without_accepted
    after = edit(graph, before, destination__must_visit=["Hidden Museum"]).run
    assert after.planning_outcome == "completed", after.explanation
    assert set(visits(before)) <= set(visits(after))


def test_several_operations_in_one_turn(trip):
    graph, _, _, before = trip
    kept_day = 1
    removed = visits(before, 2)[0][1]
    after = edit(graph, before, keep=[{"day": kept_day, "keep_times": True}], destination__avoid_places=[removed],
                 visit_requirements=[visit("Hidden Museum", day=3, earliest_start="15:00", latest_start="15:00",
                                           duration_minutes=45)]).run
    assert after.planning_outcome == "completed", after.explanation
    old, new = before.final_result.days[0], after.final_result.days[0]
    assert [(a.place_id, a.start_time) for a in old.activities] == [(a.place_id, a.start_time) for a in new.activities]
    assert removed not in {name for _, name in slots(after)}
    added = slots(after)[3, "Hidden Museum"]
    assert (added.start_time, added.departure_time) == ("15:00", "15:45")


@pytest.mark.parametrize("substitute", ["Hidden Museum", None])
def test_replacing_a_visit_fills_the_same_day(trip, substitute):
    graph, _, _, before = trip
    day, name = visits(before)[0]
    updates = {"destination__avoid_places": [name]}
    if substitute:
        updates["destination__must_visit"] = [substitute]
    after = edit(graph, before, replace=[{"place_reference": name, "with_place_reference": substitute}], **updates).run
    assert after.planning_outcome == "completed", after.explanation
    new = set(visits(after, day)) - set(visits(before, day))
    assert len(new) == 1 and (substitute is None or new == {(day, substitute)})
    assert name not in {place for _, place in slots(after)}
    assert set(visits(before)) - {(day, name)} <= set(visits(after))


def test_replacing_a_restaurant_keeps_the_meal(trip):
    graph, _, _, before = trip
    day, name = next(key for key, a in slots(before).items() if a.kind == "meal")
    after = edit(graph, before, replace=[{"place_reference": name, "day": day}]).run
    assert after.planning_outcome == "completed", after.explanation
    meals = [place for (number, place), a in slots(after).items() if number == day and a.kind == "meal"]
    assert len(meals) == 1 and meals != [name]
    assert set(visits(after)) == set(visits(before))


def test_kind_of_visit_is_a_countable_requirement(trip):
    graph, _, _, before = trip
    after = edit(graph, before, visit_requirements=[visit(taxonomy="museum", day=3, minimum_count=3)]).run
    assert after.planning_outcome == "completed", after.explanation
    assert len(visits(after, 3)) >= 3


def test_soft_visit_time_yields_to_a_closed_venue(trip):
    graph, _, _, before = trip
    after = edit(graph, before, destination__must_visit=["Morning Gallery"],
                 visit_requirements=[visit("Morning Gallery", hard=False, time_slot="evening")]).run
    assert after.planning_outcome == "completed", after.explanation
    assert any(name == "Morning Gallery" for _, name in slots(after))
    requirement, = after.solver_input.visit_requirements
    assert after.outputs["validator"].requirement_results[requirement.requirement_id] == "violated"
    assert any(w.rule == "visit_requirement" for w in after.outputs["validator"].warnings)


def test_consecutive_edits_build_on_the_latest_accepted_itinerary(trip):
    graph, _, _, run = trip
    first = edit(graph, run, visit_requirements=[visit("Hidden Museum", day=3)]).run
    assert first.planning_outcome == "completed", first.explanation
    removed = next(name for _, name in visits(first) if name != "Hidden Museum")
    second = edit(graph, GraphRun.model_validate_json(first.model_dump_json()), destination__avoid_places=[removed]).run
    assert second.planning_outcome == "completed", second.explanation
    assert (3, "Hidden Museum") in slots(second) and removed not in {name for _, name in slots(second)}
    third = edit(graph, second, visit_requirements=[visit("Hidden Museum", day=1, time_slot="morning")]).run
    assert third.planning_outcome == "completed", third.explanation
    assert (1, "Hidden Museum") in slots(third) and (3, "Hidden Museum") not in slots(third)
    assert third.outputs["request_parser"].destination.avoid_places == [removed]


# Failed edits

def test_impossible_edit_restores_the_itinerary_names_the_cause_and_allows_the_next(trip):
    graph, _, _, before = trip
    turn = edit(graph, before, visit_requirements=[visit("Morning Gallery", day=2, time_slot="afternoon")])
    assert_restored(turn, before)
    assert "Morning Gallery" in turn.reply and "buổi chiều" in turn.reply and "08:00–11:00" in turn.reply
    assert turn.run.outputs["request_parser"].visit_requirements == []
    after = edit(graph, GraphRun.model_validate_json(turn.run.model_dump_json()),
                 visit_requirements=[visit("Morning Gallery", day=2, time_slot="morning")]).run
    assert after.planning_outcome == "completed", after.explanation
    assert slots(after)[2, "Morning Gallery"].start_time < "11:00"
    assert after.interaction.input_revision > turn.run.highest_revision


def test_conflict_with_a_kept_day_names_both_requests(trip):
    graph, _, _, before = trip
    turn = edit(graph, before, keep=[{"day": 1}], visit_requirements=[visit("Hidden Museum", day=1)])
    assert_restored(turn, before)
    assert "giữ nguyên ngày 1" in turn.reply and "Hidden Museum" in turn.reply


@pytest.mark.parametrize("whole_day", [True, False])
def test_swapping_in_a_venue_held_on_another_day_explains_why(trip, whole_day):
    graph, _, _, before = trip
    first, held = visits(before)[0]
    day, old = next(key for key in visits(before) if key[0] != first)
    keep = {"day": first} if whole_day else {"place_reference": held}
    turn = edit(graph, before, keep=[keep], replace=[{"place_reference": old, "with_place_reference": held}],
                destination__must_visit=[held], destination__avoid_places=[old])
    assert_restored(turn, before)
    wish = f"giữ nguyên ngày {first}" if whole_day else "giữ địa điểm này ở đó"
    assert (f"{held} đã có ở ngày {first}, mà bạn muốn {wish}, nên chưa thể thay {old} ở ngày {day}. "
            "Bạn muốn chọn điểm khác không?") in turn.reply


def test_conflict_text_never_shows_an_internal_id(trip):
    _, _, _, before = trip
    itinerary = before.final_result.model_copy(deep=True)
    itinerary.diagnostics.unsatisfied_constraints = [
        "edit_conflict: must_visit:candidate-x-1", "edit_conflict: replace:2:candidate-x-2"]
    text = conflict_explanation(before.solver_input, itinerary, {})
    assert "candidate-" not in text and "địa điểm đã chọn" in text


def test_removing_a_kept_place_is_reported(trip):
    graph, _, _, before = trip
    day, name = visits(before)[0]
    turn = edit(graph, before, keep=[{"day": day}], destination__avoid_places=[name])
    assert_restored(turn, before)
    assert turn.edit_failure.code == "kept_part_unavailable" and name in turn.reply


@pytest.mark.parametrize("failure", ["validator", "solver", "rejected", "place_agent"])
def test_technical_failures_restore_the_accepted_run(trip, monkeypatch, failure):
    graph, components, _, before = trip
    if failure == "validator":
        monkeypatch.setattr(ItineraryValidator, "validate", AsyncMock(side_effect=RuntimeError("boom")))
    elif failure == "solver":
        monkeypatch.setattr("ai.planning.engine.CPSATPlanningEngine.plan", AsyncMock(side_effect=RuntimeError("boom")))
    elif failure == "rejected":
        original = ItineraryValidator.validate

        async def reject(self, itinerary, planning_input):
            result = await original(self, itinerary, planning_input)
            from shared.contracts import Finding
            return result.model_copy(update={"is_valid": False, "suggested_action": "fail", "violations": [
                Finding(type="test", rule="overlap", severity="hard", message="Activities overlap")]})
        monkeypatch.setattr(ItineraryValidator, "validate", reject)
    else:
        components.place_agent.find.side_effect = RuntimeError("boom")
    turn = edit(graph, before, visit_requirements=[visit("Hidden Museum", day=3)])
    assert_restored(turn, before)


def test_unknown_place_is_named_and_the_edit_is_undone(trip):
    graph, _, _, before = trip
    turn = edit(graph, before, destination__must_visit=["Atlantis"])
    assert_restored(turn, before)
    assert "Atlantis" in turn.reply


def test_question_during_an_edit_keeps_the_accepted_itinerary_until_it_ends(trip):
    graph, _, _, before = trip
    travelers = before.outputs["request_parser"].travelers.model_copy(update={"adults": None})
    request = before.outputs["request_parser"].model_copy(deep=True)
    request.travelers = travelers
    request.meta.field_decisions["travelers.adults"] = "UNASKED"
    asked = asyncio.run(graph.run_turn(request, current_date=TODAY, previous=before, answer_raw="đổi số người",
                                       from_chat=True, requested_action=MODIFY)).run
    assert asked.pending_questions and asked.edit is not None
    stored = GraphRun.model_validate_json(asked.model_dump_json())
    assert stored == asked
    complete = {"travelers__adults": 2}
    failed = edit(graph, stored, visit_requirements=[visit("Morning Gallery", day=1, time_slot="evening")], **complete)
    assert failed.edit_failure is not None
    assert failed.run.final_result == before.final_result and failed.run.outputs == before.outputs
    assert not failed.run.pending_questions
    after = edit(graph, stored, visit_requirements=[visit("Hidden Museum", day=2)], **complete).run
    assert after.planning_outcome == "completed", after.explanation
    assert set(visits(before)) <= set(visits(after))


def test_a_new_edit_can_replace_an_open_planning_question(trip):
    graph, components, _, before = trip
    find = components.place_agent.find.side_effect

    async def with_twins(request, *args, **kwargs):
        result = await find(request, *args, **kwargs)
        twins = [venue("Twin", offset=n).model_copy(update={"place_id": f"twin-{n}"}) for n in (7, 8)]
        ids = [place.place_id for place in twins]
        issues = [RecommendationIssue(code="UNRESOLVED_MUST_VISIT", reference="Twin", place_ids=ids,
                                      evidence=ReferenceEvidence(reference="Twin", match_ids=ids))]
        return InitialRecommendationResult(places=[*result, *twins], report=result.report, issues=issues if (
            "Twin" in request.destination.must_visit) else [])

    components.place_agent.find.side_effect = with_twins
    asked = edit(graph, before, destination__must_visit=["Twin"]).run
    question, = asked.pending_questions
    assert question.kind == "planning_interaction" and asked.edit is not None
    turn = chat(graph, "Thôi, thêm Hidden Museum ngày 3", call(
        change("destination.must_visit", []),
        change("visit_requirements", [requirement("Hidden Museum", day=3)])), finish(), previous=asked)
    assert turn.tool_status == "COMPLETED", turn.reply
    assert (3, "Hidden Museum") in slots(turn.run) and set(visits(before)) <= set(visits(turn.run))
    assert not turn.run.pending_questions


# Enforcement

def test_validator_rejects_an_itinerary_that_breaks_the_edit(trip):
    graph, _, _, before = trip
    after = edit(graph, before, keep=[{"day": 1}], visit_requirements=[visit("Hidden Museum", day=3)]).run
    assert after.planning_outcome == "completed", after.explanation
    assert ItineraryValidator().check(after.final_result, after.solver_input).validation.is_valid

    def rules(update):
        # The solver output stays the same. Only the conditions it is checked against change.
        planning_input = PlanningInput.model_validate(after.solver_input.model_dump() | update)
        check = ItineraryValidator().check(after.final_result, planning_input).validation
        assert not check.is_valid
        return {violation.rule for violation in check.violations}

    other_day = visit("Hidden Museum", day=2).model_dump() | {"place_id": "Hidden Museum"}
    assert "visit_requirement" in rules({"visit_requirements": [other_day]})
    baseline = after.solver_input.baseline.model_dump()
    moved = next(a for a in baseline["activities"] if a["keep"])
    moved.update(keep="time", start_time="08:01")
    assert "keep_itinerary" in rules({"baseline": baseline})


def test_conflict_diagnosis_is_minimal(trip):
    graph, _, _, before = trip
    data = before.solver_input.model_dump()
    data["visit_requirements"] = [visit(name, **fields).model_dump() | {"place_id": name} for name, fields in (
        ("Morning Gallery", {"time_slot": "evening"}), ("Museum A", {"day": 1}))]
    planning_input = PlanningInput.model_validate(data)
    assert explain_conflict(planning_input, 10) == [planning_input.visit_requirements[0].requirement_id]


# Older data

def test_untyped_must_do_no_longer_blocks_planning_or_edits(trip):
    graph, _, _, first = trip
    request = first.outputs["request_parser"].model_copy(deep=True)
    request.must_do = ["đi đâu đó thật vui"]
    run = asyncio.run(graph.run_turn(request, current_date=TODAY)).run
    assert run.planning_outcome == "completed", run.explanation
    assert "đi đâu đó thật vui" in run.explanation
    after = edit(graph, run, visit_requirements=[visit("Museum D", day=3)]).run
    assert after.planning_outcome == "completed", after.explanation
    assert after.outputs["request_parser"].must_do == ["đi đâu đó thật vui"]


# The chat boundary

def call(*changes, **kwargs):
    return planning_call(*changes, action=MODIFY, **kwargs)


def requirement(name, **fields):
    return visit(name, **fields).model_dump(mode="json")


def test_chat_applies_a_multi_operation_edit(trip):
    graph, _, _, before = trip
    day, name = visits(before)[0]
    other = 3 if day != 3 else 1
    turn = chat(graph, "Đổi một bảo tàng, thêm Hidden Museum buổi chiều", call(
        change("visit_requirements", [requirement("Hidden Museum", day=other, time_slot="afternoon")]),
        replace=[{"place_reference": name, "day": day}]), finish(), previous=before)
    assert turn.tool_status == "COMPLETED", turn.reply
    assert turn.request.destination.avoid_places == [name]
    assert (other, "Hidden Museum") in slots(turn.run) and name not in {p for _, p in slots(turn.run)}
    assert len(visits(turn.run, day)) == len(visits(before, day))


def test_chat_reports_a_failed_edit_and_keeps_the_accepted_result(trip):
    graph, _, _, before = trip
    turn = chat(graph, "Chuyển Morning Gallery sang tối", call(change("visit_requirements", [
        requirement("Morning Gallery", day=1, time_slot="evening")])), finish(), previous=before)
    assert turn.tool_status == "BLOCKED"
    assert "Morning Gallery" in turn.reply and "vẫn được giữ nguyên" in turn.reply
    assert turn.request.visit_requirements == [] and turn.run.final_result == before.final_result


def test_chat_returns_invalid_operations_to_the_orchestrator_once(trip):
    graph, _, _, before = trip
    name = visits(before)[0][1]
    bad = call(keep=[{"place_reference": "Nowhere"}], **{})
    contradictory = call(change("destination.must_visit", [name]), change("destination.avoid_places", [name]), call_id="p2")
    turn = chat(graph, "Giữ Nowhere", bad, contradictory, previous=before)
    assert turn.error == "INVALID_ANSWER" and turn.run == before
    fixed = chat(graph, "Bỏ một điểm", bad, call(change("destination.avoid_places", [name]), call_id="p2"), finish(),
                 previous=before)
    assert fixed.tool_status == "COMPLETED", fixed.reply


def test_new_untyped_must_do_is_rejected_by_the_schema(trip):
    graph, _, _, before = trip
    bad = [call(change("must_do", ["chèo thuyền"]), call_id=f"p{i}") for i in range(2)]
    turn = chat(graph, "Phải chèo thuyền", *bad, previous=before)
    assert turn.error == "INVALID_ANSWER" and turn.run == before


def test_travel_information_between_two_edits_does_not_disturb_them(trip, monkeypatch):
    import ai.orchestration.llm_orchestrator as module
    monkeypatch.setattr(module, "TravelInformationTool", lambda context, settings, *a: TravelInformationTool(
        context, settings, transport=httpx.MockTransport(forecast)))
    graph, _, _, before = trip
    first = chat(graph, "Thêm Hidden Museum ngày 3", call(change("visit_requirements", [
        requirement("Hidden Museum", day=3)])), finish(), previous=before)
    assert first.tool_status == "COMPLETED", first.reply
    weather_call = {"kind": "tools", "tool_calls": [{"id": "weather", "name": "get_travel_information", "arguments":
                    weather(response_mode="brief_weather").model_dump(mode="json")}]}
    info = chat(graph, "Thời tiết Đà Lạt hôm nay?", weather_call, previous=first.run)
    assert info.tool_status == "COMPLETED" and info.run == first.run
    name = next(name for _, name in visits(first.run) if name != "Hidden Museum")
    second = chat(graph, "Bỏ một bảo tàng", call(change("destination.avoid_places", [name])), finish(),
                  previous=info.run)
    assert second.tool_status == "COMPLETED", second.reply
    assert (3, "Hidden Museum") in slots(second.run) and name not in {p for _, p in slots(second.run)}


# A required meal that no longer fits the requested hours

SHORT_DAYS = [dict(day=n, activity_start="09:00", activity_end="18:00", return_by=None, start_location=None,
                   end_location=None, min_activities=None, target_activities=None, max_activities=None,
                   rest_minutes=None, pace_override=None) for n in (1, 2, 3)]


def meal(role, **fields):
    return {"role": role, "first_day": 1, "last_day": 3, "minimum_count": 1, "is_hard": True, "provenance": FACT, **fields}


@pytest.fixture
def meal_question(trip):
    from ai.planning.constraint_planner import DeterministicConstraintPlanner

    graph, components, _, before = trip
    components.constraint_planner = DeterministicConstraintPlanner()
    asked = chat(graph, "Kết thúc trước 18h", call(
        change("daily_preferences", SHORT_DAYS), change("meal_requirements", [meal("dinner")])), previous=before)
    return graph, before, asked


def reply(graph, asked, text, *changes, **kwargs):
    question = asked.run.pending_questions[0]
    return chat(graph, text, planning_call(*changes, **kwargs), finish(), previous=asked.run,
                question_id=question.question_id, episode_id=question.episode_id)


def test_meal_outside_the_new_hours_asks_which_one_to_change(meal_question):
    _, before, asked = meal_question
    assert asked.tool_status == "NEEDS_INPUT" and asked.error is None and asked.edit_failure is None
    assert "Bữa tối ngày 1, 2, 3 cần 60 phút trong khung 17:30–19:30, nhưng lịch kết thúc lúc 18:00." in asked.reply
    assert "bỏ bữa tối khỏi lịch, hay kết thúc muộn hơn (từ 18:30 trở đi)?" in asked.reply
    assert "Lịch hiện tại vẫn được giữ" in asked.reply
    # Neither side is changed before the user answers, and the accepted itinerary stays available.
    request = asked.run.outputs["request_parser"]
    assert {day.activity_end for day in request.daily_preferences} == {"18:00"}
    assert [r.role for r in request.meal_requirements] == ["dinner"] and not request.omitted_meals
    itinerary, _, accepted, _ = accepted_itinerary(asked.run)
    assert itinerary == before.final_result and accepted == before.outputs["request_parser"]
    stored = GraphRun.model_validate_json(asked.run.model_dump_json())
    assert stored.model_dump(mode="json") == asked.run.model_dump(mode="json")
    assert stored.pending_questions[0].resolves_conflict


def test_skipping_the_meal_finishes_the_edit(meal_question):
    graph, _, asked = meal_question
    done = reply(graph, asked, "Bỏ bữa tối", change("meal_requirements", []),
                 change("omitted_meals", [{"role": "dinner", "day": None}]),
                 bindings=[dict(item_no=1, paths=["meal_requirements", "omitted_meals"], evidence="Bỏ bữa tối")])
    assert done.tool_status == "COMPLETED", done.reply
    activities = slots(done.run).values()
    assert all(a.departure_time <= "18:00" for a in activities) and not any(a.meal_type == "dinner" for a in activities)
    assert done.run.edit is None


def test_finishing_later_keeps_the_meal(meal_question):
    graph, _, asked = meal_question
    later = [dict(day, activity_end="20:00") for day in SHORT_DAYS]
    done = reply(graph, asked, "Kết thúc lúc 20h", change("daily_preferences", later),
                 bindings=[dict(item_no=1, paths=["daily_preferences"], evidence="Kết thúc lúc 20h")])
    assert done.tool_status == "COMPLETED", done.reply
    assert any(a.meal_type == "dinner" for a in slots(done.run).values())


def test_swap_sent_while_the_question_is_open_is_not_lost(meal_question):
    graph, before, asked = meal_question
    day, name = visits(before)[0]
    question = asked.run.pending_questions[0]
    again = chat(graph, "Thay điểm đầu bằng Hidden Museum", call(replace=[dict(
        place_reference=name, day=day, with_place_reference="Hidden Museum")]), previous=asked.run,
        question_id=question.question_id, episode_id=question.episode_id)
    assert again.tool_status == "NEEDS_INPUT" and "Bữa tối" in again.reply
    assert again.run.edit.plan.replacements
    done = reply(graph, again, "Bỏ bữa tối", change("meal_requirements", []),
                 change("omitted_meals", [{"role": "dinner", "day": None}]))
    assert done.tool_status == "COMPLETED", done.reply
    assert (day, "Hidden Museum") in slots(done.run) and (day, name) not in slots(done.run)


def test_meal_conflict_is_explained_when_no_question_is_left(trip):
    from ai.planning.constraint_planner import DeterministicConstraintPlanner

    graph, components, _, before = trip
    components.constraint_planner = DeterministicConstraintPlanner()
    before = before.model_copy(deep=True)
    before.state.clarification_round = before.state.max_clarification_rounds
    turn = chat(graph, "Kết thúc trước 18h", call(
        change("daily_preferences", SHORT_DAYS), change("meal_requirements", [meal("dinner")])), previous=before)
    assert_restored(turn, before)
    assert "17:30–19:30" in turn.reply and "thiếu dữ liệu" not in turn.reply


@pytest.mark.parametrize("requirement_fields,hours,expected", [
    (dict(role="dinner", first_day=2, last_day=2), ("09:00", "18:00"), "Bữa tối ngày 2 cần 40 phút"),
    (dict(role="lunch"), ("14:00", "21:00"), "bắt đầu sớm hơn (chậm nhất 13:20)"),
    (dict(role="dinner", earliest_start="19:00", latest_end="20:00"), ("09:00", "19:15"), "từ 19:40 trở đi"),
])
def test_meal_conflicts_name_the_meal_and_the_hours(requirement_fields, hours, expected):
    from ai.planning.constraint_planner import ConstraintPlanningError, DeterministicConstraintPlanner, PlannerDefaults
    from ai.workflows.planning.planning_response import meal_conflict_text

    payload = fixture("trip_request")
    payload["daily_preferences"] = [dict(day, activity_start=hours[0], activity_end=hours[1]) for day in SHORT_DAYS]
    payload["meal_requirements"] = [meal(**requirement_fields)]
    payload["meta"]["field_sources"].update({f"daily_preferences.{i}.{name}": "user"
                                             for i in range(3) for name in ("activity_start", "activity_end")})
    defaults = PlannerDefaults(min_activities=0, target_activities=2, max_activities=6, rest_minutes=0, pace="balanced",
                               interests=[], allow_preference_defaults=True)
    with pytest.raises(ConstraintPlanningError) as caught:
        DeterministicConstraintPlanner().plan(TripRequest.model_validate(payload), defaults)
    assert all(issue.meal_conflicts for issue in caught.value.issues)
    text = " ".join(meal_conflict_text([c for issue in caught.value.issues for c in issue.meal_conflicts]))
    assert expected in text
