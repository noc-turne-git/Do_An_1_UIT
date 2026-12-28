"""Child ages are collected once, before planning, and only decide who pays for food."""
from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest

from ai.agents.budget.contracts import Group, Unit
from ai.agents.budget.coverage import unpriced_meal_provider
from ai.planning.handoff_adapter import _price_snapshot
from ai.planning.price_limits import check_price_limit
from ai.workflows.clarification.clarification_answers import exact_trip_answer, validate_bindings
from ai.workflows.clarification.clarification_questions import QuestionSpec, attach_identity, prepare_question
from ai.workflows.planning.graph_workflow import GraphRun
from ai.workflows.planning.mock_workflow import fixture
from ai.workflows.request_updates import Change, RequestPatch, apply_changes
from shared.contracts import CHILD_AGES_FIELD, TripRequest
from test_budget_acceptance import input_for, place, price_row, run
from test_budget_prices import snapshot
from test_budget_published_conditions import reviewed
from test_planning_handoff import build, evaluated, graph_data

TODAY = date(2026, 11, 4)


@pytest.fixture
def anyio_backend():
    return "asyncio"


def request_with(children, ages=()):
    request = TripRequest.model_validate(fixture("trip_request"))
    request.travelers.children, request.travelers.children_ages = children, list(ages)
    return request


def edit(request, *changes):
    return apply_changes(request, RequestPatch(changes=[
        Change(path=path, value_json=value, decision=decision) for path, value, decision in changes]), current_date=TODAY)


@pytest.mark.anyio
@pytest.mark.parametrize("children,ages", [(0, []), (1, [4]), (2, [4, 9])])
async def test_no_age_question_without_children_or_with_known_ages(graph_data, children, ages):
    done = (await build(graph_data, interactions_enabled=True).run_turn(
        request_with(children, ages), current_date=TODAY)).run
    assert not done.pending_questions
    assert "budget_module" in done.outputs


@pytest.mark.anyio
@pytest.mark.parametrize("known", [[], [4]])
async def test_all_ages_are_asked_once_before_planning_and_reused_when_replanning(graph_data, known):
    components, budget = graph_data
    graph = build(graph_data, interactions_enabled=True)
    waiting = (await graph.run_turn(request_with(3, known), current_date=TODAY)).run
    question, = waiting.pending_questions
    assert question.kind == "trip_request" and question.fields == [CHILD_AGES_FIELD]
    components.place_agent.find.assert_not_called()
    budget.evaluate.assert_not_called()

    saved = GraphRun.model_validate_json(waiting.model_dump_json())
    answered = edit(saved.outputs["request_parser"], (CHILD_AGES_FIELD, "[4, 5, 6]", "SPECIFIED"))
    done = (await graph.run_turn(answered, previous=saved, current_date=TODAY, answer_raw="4, 5, 6",
                                 episode_id=question.episode_id, question_id=question.question_id)).run
    assert not done.pending_questions
    assert done.answers_history[-1].resolved_fields == [CHILD_AGES_FIELD]
    assert budget.evaluate.await_args.args[0].request.travelers.children_ages == [4, 5, 6]

    resumed = GraphRun.model_validate_json(done.model_dump_json())
    calls = budget.evaluate.await_count
    changed = edit(resumed.outputs["request_parser"], ("budget.amount", "9000000", "SPECIFIED"))
    replanned = (await graph.run_turn(changed, previous=resumed, current_date=TODAY, answer_raw="Tăng ngân sách")).run
    assert not replanned.pending_questions
    assert budget.evaluate.await_count > calls
    assert replanned.outputs["request_parser"].travelers.children_ages == [4, 5, 6]


@pytest.mark.anyio
async def test_declined_ages_are_not_asked_again(graph_data):
    graph = build(graph_data, interactions_enabled=True)
    waiting = (await graph.run_turn(request_with(1), current_date=TODAY)).run
    question, = waiting.pending_questions
    declined = edit(waiting.outputs["request_parser"], (CHILD_AGES_FIELD, "null", "DECLINED"))
    done = (await graph.run_turn(declined, previous=waiting, current_date=TODAY, answer_raw="chưa biết",
                                 episode_id=question.episode_id, question_id=question.question_id)).run
    assert not done.pending_questions
    assert done.answers_history[-1].declared_unknown_fields == [CHILD_AGES_FIELD]
    assert done.outputs["request_parser"].travelers.meal_payers == 3


def test_partial_payload_keeps_ages_only_for_the_same_children():
    previous = edit(request_with(2), (CHILD_AGES_FIELD, "[4, 9]", "SPECIFIED"))
    kept = request_with(2).preserve_answers(previous)
    assert kept.travelers.children_ages == [4, 9] and not kept.should_ask(CHILD_AGES_FIELD)
    assert request_with(3).preserve_answers(previous).should_ask(CHILD_AGES_FIELD)
    assert edit(previous, ("travelers.children", "3", "SPECIFIED")).should_ask(CHILD_AGES_FIELD)


@pytest.mark.parametrize("raw,expected", [
    ("4, 6", "[4, 6]"), ("4 tuổi và 6 tuổi", "[4, 6]"), ("4", None), ("4, 18", None),
    ("bé lớn 6, bé nhỏ kém 2 tuổi", None), ("4 tháng và 6 tuổi", None),
])
def test_literal_age_list_needs_no_model_call(raw, expected):
    question = prepare_question(QuestionSpec("trip_request", (CHILD_AGES_FIELD,)))
    context = SimpleNamespace(
        question=question, answer=None, question_id=question.question_id, episode_id=question.episode_id,
        previous=SimpleNamespace(itinerary_requested=True, state=SimpleNamespace(status="clarifying")),
        content=raw, request=request_with(2))
    args = exact_trip_answer(context)
    assert (args.changes[0].value_json if args else None) == expected


def test_ages_may_accompany_the_child_count_answer():
    question = prepare_question(QuestionSpec("trip_request", ("travelers.children", "preferences.pace")))
    question = attach_identity(question, question_id=uuid4(), episode_id=uuid4(),
                               intent_snapshot="UNSPECIFIED", round=1)
    args = SimpleNamespace(selected_option_id=None, proposal_response=None, changes=[
        Change(path="travelers.children", value_json="1", decision="SPECIFIED"),
        Change(path=CHILD_AGES_FIELD, value_json="[4]", decision="SPECIFIED")],
        bindings=[SimpleNamespace(item_no=1, paths=["travelers.children", CHILD_AGES_FIELD], evidence="1 bé 4 tuổi")])
    validate_bindings(question, args, "1. 1 bé 4 tuổi")


def food_price(snapshot, ages, *, source="reviewed"):
    meal = place("meal", "restaurant")
    data = input_for(meal, adults=2, amount=3_000_000, nights=0, includes=("food",))
    data.request.travelers.children, data.request.travelers.children_ages = len(ages), list(ages)
    row = price_row(meal, 100_000, 130_000, scope="main_dish_meal", unit=Unit.MEAL)
    if source == "reviewed":
        row.price["agent_c_budget"] = reviewed(
            min_vnd=100_000, max_vnd=130_000, unit=Unit.MEAL, service_scope="main_dish_meal", requires_conditions=True)
    elif source == "legacy":
        row.price = {"currency": "VND", "scope": "main_dish_meal", "unit": Unit.MEAL, "min": 100_000, "max": 130_000}
    evaluation, _ = run(snapshot, data, [row])
    return evaluation


@pytest.mark.parametrize("source", ["reviewed", "direct", "legacy"])
@pytest.mark.parametrize("ages,payers", [
    ([], 2), ([4], 2), ([5], 3), ([6], 3), ([4, 5, 6], 4), ([0, 4], 2),
])
def test_only_children_from_five_pay_for_meals(snapshot, source, ages, payers):
    evaluation = food_price(snapshot, ages, source=source)
    item, = evaluation.places
    party = 2 + len(ages)
    assert evaluation.trip_budget.party_size == party
    assert item.price_status != "UNKNOWN"
    cost = _price_snapshot(item, party, None)
    assert cost.matches_evaluation()
    assert (cost.group_cost().min, cost.group_cost().max) == (100_000 * payers, 130_000 * payers)


def test_free_child_does_not_lower_the_fare_checked_by_a_price_cap(snapshot):
    item, = food_price(snapshot, [4]).places
    limit = SimpleNamespace(currency="VND", unit="VND_PER_PERSON_MEAL", service_scope="main_dish_meal",
                            comparison="lte", amount=100_000)
    evidence = item.model_dump(mode="json") | {"charge_unit": item.price_unit, "charge_scope": "main_dish_meal"}
    limit.unit = item.price_unit
    assert item.price_max < limit.amount
    assert check_price_limit(limit, evidence, currency="VND", status=item.price_status,
                             maximum=item.price_max, booking_max=item.booking_max_total_vnd) == "ABOVE_LIMIT"


def test_missing_child_admission_uses_the_adult_fare_as_an_estimate(snapshot):
    museum = place("museum")
    data = input_for(museum, adults=2, amount=3_000_000, nights=0)
    data.request.travelers.children, data.request.travelers.children_ages = 1, [4]
    row = price_row(museum)
    row.price["agent_c_budget"] = reviewed(unit=Unit.VISIT, service_scope="admission", requires_conditions=True)
    evaluation, _ = run(snapshot, data, [row])
    fare, = evaluation.places
    assert fare.price_status == "ESTIMATED"
    assert (fare.price_min, fare.price_max) == (fare.published_price.default_rate.min_vnd,
                                                fare.published_price.default_rate.max_vnd)
    assert "child_fare_estimated_from_adult" in fare.warnings


def test_missing_meal_message_separates_price_from_opening_hours(graph_data, monkeypatch):
    from ai.workflows.planning import graph_workflow
    from test_planning_handoff import execute

    graph = build(graph_data, interactions_enabled=True)
    finished = execute(graph)
    missing = [SimpleNamespace(actual="lunch", day=1, expected="no_eligible_provider")]
    for unpriced, text in ((True, "thiếu giá"), (False, "không có quán phù hợp khung giờ")):
        current = finished.model_copy(deep=True)
        monkeypatch.setattr(graph_workflow, "unpriced_meal_provider", lambda *args, value=unpriced: value)
        graph._ask_about_missing_meals(current, current.outputs["request_parser"], missing)
        assert text in current.explanation


def test_unpriced_provider_must_fit_the_meal_window():
    from shared.contracts import MealWindow, WeeklyHours

    data = input_for(place("anchor"))
    day = data.time_constraints.days[0].model_copy(deep=True)
    day.meal_windows = [MealWindow(type="lunch", start="11:30", end="13:00", duration_minutes=40, required=False)]
    weekday = day.date.isoweekday()
    for (opening, closing), unknown, expected in (
            (("10:00", "14:00"), True, True), (("10:00", "14:00"), False, False), (("17:00", "21:00"), True, False)):
        venue = place("venue", "restaurant")
        venue.opening_hours.weekly_schedule = [WeeklyHours(weekday=weekday, open=opening, close=closing, is_closed=False)]
        venue.visit_duration.typical_minutes = venue.visit_duration.min_minutes = 40
        item = evaluated(venue, {"lunch": None}, unknown=unknown)
        assert item.group == Group.FOOD
        assert unpriced_meal_provider(SimpleNamespace(places=[item]), day, "lunch", set()) is expected


@pytest.mark.parametrize("reply,ages", [("4, 6", [4, 6]), ("chưa biết", [])])
def test_chat_age_answer_continues_planning_without_a_model_call(reply, ages):
    from ai.agents.llm import MockLLMAdapter
    from orchestrator_support import chat
    from test_graph_workflow import execute, workflow

    graph = workflow()
    waiting = execute(graph, request_with(2))
    question, = waiting.pending_questions
    assert question.fields == [CHILD_AGES_FIELD]
    result = chat(graph, reply, previous=waiting, question_id=question.question_id,
                  episode_id=question.episode_id, llm=MockLLMAdapter([]))
    assert not result.error
    assert not result.run.pending_questions
    assert result.request.travelers.children_ages == ages
    assert "budget_module" in result.run.outputs
