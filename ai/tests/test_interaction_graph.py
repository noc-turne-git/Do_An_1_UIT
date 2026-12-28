from datetime import date, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from ai.agents.budget.contracts import BudgetInput, Group
from ai.workflows.clarification.clarification_policy import ClarificationPolicy
from ai.workflows.planning.graph_workflow import GraphRun, LangGraphOrchestrator
from ai.schemas.interaction_contracts import (
    InitialRecommendationResult, InteractionAnswer, SearchPurpose, SupplementalSearchResult, TargetOutcome,
)
from ai.workflows.planning.mock_workflow import fixture, mock_components
from ai.workflows.request_updates import Change, RequestPatch, apply_changes
from ai.workflows.planning.score_aggregation import ScoreWeights
from ai.workflows.turns import StaleTurn
from shared.contracts import AnswerHistory, BudgetResult, Destination, DestinationResult, MealRequirement, TripRequest
from test_planning_handoff import build, candidate, evaluated, graph_data
from test_budget_prices import published_payload


TODAY = date(2026, 11, 4)


@pytest.fixture
def anyio_backend():
    return "asyncio"


async def start(graph):
    request = TripRequest.model_validate(fixture("trip_request"))
    return (await graph.run_turn(request, current_date=TODAY)).run


@pytest.mark.anyio
async def test_chat_collects_budget_when_reusing_time_constraints(graph_data):
    run = await start(build(graph_data, interactions_enabled=True, stop_after='constraint_planner'))
    graph = build(graph_data, interactions_enabled=True, execute_handoff=True)
    request = run.outputs['request_parser']
    payload = request.model_dump()
    for path in ('budget.amount', 'budget.scope'):
        payload['budget'][path.split('.')[1]] = None
        payload['meta']['field_decisions'][path] = 'UNASKED'
    missing_budget = TripRequest.model_validate(payload)

    # The budget edit retains the time-constraint artifact.
    assert {'budget.amount', 'budget.scope'} <= set(missing_budget.missing_fields)
    graph._outcome(run, 'request_parser', missing_budget)

    question, = run.pending_questions
    assert question.fields == ['budget.amount', 'budget.scope']
    assert run.solver_input is None


@pytest.mark.anyio
async def test_budget_input_resolves_hard_meal_place_from_typed_request(graph_data):
    graph = build(graph_data, interactions_enabled=True)
    run = await start(graph)
    name = run.outputs["place_agent"][0].name
    request = run.outputs["request_parser"].model_copy(deep=True)
    request.destination.must_visit = []
    request.meal_requirements = [MealRequirement(
        place_reference=name, role="lunch", is_hard=True,
        provenance={"source": "user", "evidence": f"Lunch at {name}"},
    )]
    outputs = run.outputs | {"request_parser": request}
    data = graph._budget_input(run, outputs)
    assert data.must_visit_resolutions == {name: run.outputs["place_agent"][0].place_id}


def proposal_answer(question, reply, confirmed):
    return AnswerHistory(answer_id=uuid4(), question_id=question.question_id,
        episode_id=question.episode_id, round=question.round, kind=question.kind,
        asked_fields=question.fields, question=question.question, answer_raw=reply,
        resolved_fields=question.fields if confirmed else [], declared_unknown_fields=[],
        confirmed_proposal_id=question.constraint_proposal.proposal_id, constraint_confirmed=confirmed)


@pytest.mark.anyio
@pytest.mark.parametrize("includes", [["food", "local_transport"], ["all"]])
async def test_transport_in_budget_plans_without_asking_and_keeps_the_request(graph_data, includes):
    graph = build(graph_data, interactions_enabled=True, require_destination_timezone=True)
    original = TripRequest.model_validate(fixture("trip_request"))
    original.budget.includes = includes
    run = (await graph.run_turn(original, current_date=TODAY)).run
    assert not run.errors
    assert not any(question.constraint_proposal for question in run.pending_questions)
    assert run.outputs["request_parser"].budget == original.budget
    assert "transport_budget_out_of_scope" not in run.outputs["planning_input_builder"].blockers


@pytest.mark.anyio
async def test_transport_only_budget_stops_with_an_explanation(graph_data):
    graph = build(graph_data, interactions_enabled=True, require_destination_timezone=True)
    original = TripRequest.model_validate(fixture("trip_request"))
    original.budget.includes = ["local_transport"]
    run = (await graph.run_turn(original, current_date=TODAY)).run
    assert run.state.status == "awaiting_relaxation"
    assert not run.pending_questions
    assert "chưa tính chi phí di chuyển" in run.explanation
    assert run.outputs["request_parser"].budget == original.budget
    assert set(run.outputs) == {"request_parser"}


def typed_answer(question, action, option_id=None):
    submitted = InteractionAnswer(question_id=question.question_id,
                                  expected_input_revision=question.interaction["input_revision"],
                                  action=action, option_id=option_id)
    return AnswerHistory(
        answer_id=uuid4(), question_id=question.question_id, episode_id=question.episode_id,
        round=question.round, kind=question.kind, asked_fields=question.fields, question=question.question,
        answer_raw="Xác nhận", resolved_fields=[], declared_unknown_fields=[],
        interaction=submitted.model_dump(mode="json"),
    )


@pytest.mark.anyio
async def test_versioned_graph_handoff_and_dependency_edits(graph_data):
    graph = build(graph_data, interactions_enabled=True, require_destination_timezone=True)
    first = await start(graph)
    assert not first.errors
    handoff = first.outputs["planning_input_builder"]
    assert handoff.lineage.input_revision == 0
    assert first.interaction.phase in {"HANDOFF_READY", "HANDOFF_BLOCKED"}
    assert GraphRun.model_validate_json(first.model_dump_json()) == first
    bad = first.model_dump(mode="json")
    bad["interaction"]["workflow_id"] = str(uuid4())
    with pytest.raises(ValueError, match="lineage does not belong"):
        GraphRun.model_validate(bad)
    changed_pool = first.model_dump(mode="json")
    changed_pool["outputs"]["place_agent"][0]["name"] = "Payload tampered after the checkpoint"
    with pytest.raises(ValueError, match="signed snapshot"):
        GraphRun.model_validate(changed_pool)
    refs = first.state.artifacts

    request = first.outputs["request_parser"].model_copy(deep=True)
    request.budget.amount += 1
    second = (await graph.run_turn(request, current_date=TODAY, previous=first,
                                  answer_raw="Đổi ngân sách")).run
    assert not second.errors
    assert second.interaction.input_revision == 1
    assert second.state.artifacts.destination_result_id == refs.destination_result_id
    assert second.state.artifacts.time_constraints_id == refs.time_constraints_id
    assert second.state.artifacts.candidates_id == refs.candidates_id
    assert second.state.artifacts.costed_candidates_id != refs.costed_candidates_id
    assert GraphRun.model_validate_json(second.model_dump_json()) == second
    assert second.outputs["planning_input_builder"].request.budget.amount == request.budget.amount
    assert refs.planning_input_id in second.artifacts
    components, budget = graph_data
    components.planning_engine.plan.assert_not_called()
    assert components.place_agent.find.await_count == 1
    assert budget.evaluate.await_count == 2


@pytest.mark.anyio
@pytest.mark.parametrize("edit,planner_reruns", [
    ("adult_count", False), ("must_visit", False), ("avoid_place", False), ("activity_window", True),
    ("interests", True), ("planner_defaults", True),
])
async def test_edit_reuses_only_compatible_upstream_refs(graph_data, edit, planner_reruns):
    components, budget = graph_data
    graph = build(graph_data, interactions_enabled=True)
    before = await start(graph)
    request = before.outputs["request_parser"].model_copy(deep=True)
    if edit == "adult_count":
        request.travelers.adults += 1
    elif edit == "must_visit":
        request.destination.must_visit = ["required"]
    elif edit == "avoid_place":
        request.destination.avoid_places = ["outside-fixture"]
    elif edit == "interests":
        request.preferences.interests = ["history"]
    elif edit == "planner_defaults":
        graph.defaults["activity_start"] = "08:00"
        request.budget.amount += 1
    else:
        request.daily_preferences[0].activity_start = "09:30"
    after = (await graph.run_turn(request, current_date=TODAY, previous=before, answer_raw=edit)).run
    assert not after.errors
    prior, active = before.state.artifacts, after.state.artifacts
    assert prior.destination_result_id == active.destination_result_id
    assert (prior.time_constraints_id != active.time_constraints_id) is planner_reruns
    assert prior.candidates_id != active.candidates_id
    assert components.place_agent.find.await_count == budget.evaluate.await_count == 2
    assert components.place_agent.find.await_args.args[0] == after.outputs["request_parser"]
    assert budget.evaluate.await_args.args[0].time_constraints == after.outputs["constraint_planner"]
    assert after.outputs["planning_input_builder"].lineage.input_revision == 1


@pytest.mark.anyio
async def test_explicit_destination_edit_rebuilds_a_b_c_and_time_refs(graph_data):
    components, budget = graph_data
    original = DestinationResult.model_validate(fixture("destination_result"))
    replacement = original.model_copy(deep=True)
    replacement.selected_region.city = "Huế"
    replacement.selected_region.province = None
    components.destination_agent.select = AsyncMock(side_effect=[original, replacement])
    graph = build(graph_data, interactions_enabled=True, require_destination_timezone=True)
    before = await start(graph)
    request = before.outputs["request_parser"].model_copy(deep=True)
    request.destination.city = "Huế"
    request.destination.province = None
    after = (await graph.run_turn(request, current_date=TODAY, previous=before, answer_raw="Chuyển sang Huế")).run
    assert not after.errors
    assert after.outputs["planning_input_builder"].destination.selected_region.city == "Huế"
    for field in ("destination_result_id", "time_constraints_id", "candidates_id", "costed_candidates_id",
                  "planning_input_id"):
        assert getattr(before.state.artifacts, field) != getattr(after.state.artifacts, field)
    assert components.destination_agent.select.await_count == components.place_agent.find.await_count == 2
    assert budget.evaluate.await_count == 2


@pytest.mark.anyio
async def test_score_weight_change_rebuilds_only_handoff(graph_data):
    components, budget = graph_data
    before = await start(build(graph_data, interactions_enabled=True))
    weights = ScoreWeights(place_weight=.7, budget_weight=.3)
    graph = build(graph_data, interactions_enabled=True, score_weights=weights)
    after = (await graph.run_turn(before.outputs["request_parser"], current_date=TODAY, previous=before)).run
    assert not after.errors
    prior, active = before.state.artifacts, after.state.artifacts
    assert prior.model_dump(exclude={"planning_input_id"}) == active.model_dump(exclude={"planning_input_id"})
    assert prior.planning_input_id != active.planning_input_id
    assert after.outputs["planning_input_builder"].score_weights == weights
    assert before.outputs["planning_input_builder"].score_weights == ScoreWeights(place_weight=1, budget_weight=0)
    components.place_agent.find.assert_awaited_once()
    budget.evaluate.assert_awaited_once()


@pytest.mark.anyio
@pytest.mark.parametrize("legacy_evidence", ["fixed_costs", "incomplete_evaluation"])
async def test_resume_legacy_budget_checkpoint_hydrates_c_before_handoff(graph_data, legacy_evidence):
    components, budget = graph_data
    mocks = mock_components()
    components.budget_module = mocks.budget_module
    components.place_agent.find = AsyncMock(wraps=mocks.place_agent.find)
    legacy = LangGraphOrchestrator(components, defaults=fixture("planner_defaults"), stop_after="budget_module")
    before = await start(legacy)
    assert isinstance(before.outputs["budget_module"], BudgetResult)
    assert before.interaction is None
    snapshot = before.model_dump(mode="json")
    if legacy_evidence == "incomplete_evaluation":
        current = await budget.evaluate(BudgetInput(
            request=before.outputs["request_parser"], destination=before.outputs["destination_agent"],
            time_constraints=before.outputs["constraint_planner"], places=before.outputs["place_agent"],
        ))
        budget.evaluate.reset_mock()
        snapshot["outputs"]["budget_module"] = current.model_dump(mode="json", exclude={"diagnostics", "required_cost"})
        snapshot["artifacts"][str(before.state.artifacts.costed_candidates_id)] = snapshot["outputs"]["budget_module"]
    restored = GraphRun.model_validate(snapshot)
    current = build(graph_data, interactions_enabled=True)
    after = (await current.run_turn(restored.outputs["request_parser"], current_date=TODAY, previous=restored)).run
    assert not after.errors
    assert after.interaction is None
    assert after.state.artifacts.candidates_id == before.state.artifacts.candidates_id
    assert after.state.artifacts.costed_candidates_id != before.state.artifacts.costed_candidates_id
    assert after.outputs["planning_input_builder"].budget_evaluation == after.outputs["budget_module"]
    components.place_agent.find.assert_awaited_once()
    budget.evaluate.assert_awaited_once()


@pytest.mark.anyio
@pytest.mark.parametrize(("stage", "expected_c_calls"), [("place_agent", 0), ("budget_module", 1)])
async def test_versioned_stop_after_b_or_c_resumes_at_next_missing_artifact(graph_data, stage, expected_c_calls):
    components, budget = graph_data
    stopped = await start(build(graph_data, interactions_enabled=True, stop_after=stage))
    assert not stopped.errors
    assert budget.evaluate.await_count == expected_c_calls
    assert stopped.interaction.decision.reason_code == "REQUESTED_CHECKPOINT"
    assert "planning_input_builder" not in stopped.outputs
    restored = GraphRun.model_validate_json(stopped.model_dump_json())
    graph = build(graph_data, interactions_enabled=True)
    result = (await graph.run_turn(restored.outputs["request_parser"], current_date=TODAY, previous=restored)).run
    assert not result.errors
    assert result.state.artifacts.candidates_id == stopped.state.artifacts.candidates_id
    assert "planning_input_builder" in result.outputs
    budget.evaluate.assert_awaited_once()
    components.planning_engine.plan.assert_not_called()


@pytest.mark.anyio
async def test_destination_question_resumes_with_selected_option_before_b(graph_data):
    components, _ = graph_data
    select = components.destination_agent.select

    async def resolve(request):
        if request.destination.destination_source == "user":
            return DestinationResult.model_validate(fixture("destination_result"))
        return await select(request)

    components.destination_agent.select = AsyncMock(side_effect=resolve)
    graph = build(graph_data, interactions_enabled=True, require_destination_timezone=True)
    request = TripRequest.model_validate(fixture("trip_request"))
    city = request.destination.city
    request.destination = Destination.model_validate(request.destination.model_dump() | {
        "city": None, "selection_mode": "ambiguous", "candidate_cities": [city, "Huế"],
        "selection_intent": "ANY_DESTINATION", "selection_authority": "USER", "destination_source": None,
        "selection_provenance": None,
    })
    waiting = (await graph.run_turn(request, current_date=TODAY)).run
    assert not waiting.errors
    question, = waiting.pending_questions
    assert question.kind == "destination_choice" and waiting.interaction.phase == "WAITING_USER"
    legacy_dump = waiting.model_dump(mode="json", exclude={"interaction"})
    assert GraphRun.model_validate(legacy_dump).pending_questions == [question]
    assert "interaction" not in GraphRun.model_validate(legacy_dump).model_dump(mode="json")
    components.place_agent.find.assert_not_called()
    option = next(option for option in question.options if option.city == city)
    answer = AnswerHistory(
        answer_id=uuid4(), question_id=question.question_id, episode_id=question.episode_id,
        round=question.round, kind=question.kind, asked_fields=question.fields,
        question=question.question, answer_raw=option.option_id, resolved_fields=["destination.city"],
        declared_unknown_fields=[], selected_option_id=option.option_id,
    )
    result = (await graph.run_turn(request, current_date=TODAY, previous=waiting, answer=answer)).run
    assert not result.errors
    handoff = result.outputs["planning_input_builder"]
    assert handoff.request.destination.city == city
    assert handoff.destination.destination_source == "user"
    assert handoff.request.trip.timezone == "Asia/Ho_Chi_Minh"
    components.place_agent.find.assert_awaited_once()
    components.planning_engine.plan.assert_not_called()


@pytest.mark.anyio
async def test_current_policy_requires_delegation_at_destination_question_limit(graph_data):
    components, budget = graph_data
    graph = build(graph_data, interactions_enabled=True, require_destination_timezone=True,
                  clarification_policy=ClarificationPolicy(max_destination_rounds=1))
    request = TripRequest.model_validate(fixture("trip_request"))
    request.destination = Destination.model_validate(request.destination.model_dump() | {
        "city": None, "selection_mode": "ambiguous", "selection_intent": "ANY_DESTINATION",
        "selection_authority": "USER", "destination_source": None, "selection_provenance": None,
    })
    waiting = (await graph.run_turn(request, current_date=TODAY)).run
    question, = waiting.pending_questions
    assert waiting.state.destination_round == waiting.state.max_destination_rounds == 1
    assert waiting.interaction.phase == "WAITING_USER"
    components.place_agent.find.assert_not_called()
    budget.evaluate.assert_not_called()
    with pytest.raises(StaleTurn):
        await graph.run_turn(request, current_date=TODAY, previous=waiting, answer_raw="Bạn chọn giúp mình",
                             question_id=question.question_id, episode_id=uuid4())
    final = (await graph.run_turn(request, current_date=TODAY, previous=waiting, answer_raw="Bạn chọn giúp mình",
                                  question_id=question.question_id, episode_id=question.episode_id)).run
    assert not final.errors
    assert final.outputs["destination_agent"].selection_method == "AGENT_DELEGATED"
    assert final.outputs["request_parser"].trip.timezone == "Asia/Ho_Chi_Minh"
    assert final.destination_conversation.delegated_candidate_ids == []
    components.place_agent.find.assert_awaited_once()
    budget.evaluate.assert_awaited_once()


@pytest.mark.anyio
async def test_local_boundary_answer_reuses_destination_and_clips_the_b_input(graph_data):
    components, _ = graph_data
    components.destination_agent.select = AsyncMock(wraps=components.destination_agent.select)
    graph = build(graph_data, interactions_enabled=True, require_destination_timezone=True)
    request = TripRequest.model_validate(fixture("trip_request"))
    start_date = request.trip.start_date
    broken = request.model_dump(mode="json")
    broken["trip"]["arrival"]["datetime"] = f"{start_date - timedelta(days=1)}T12:00:00+07:00"
    broken["meta"]["field_sources"]["trip.arrival.datetime"] = "user"
    waiting = (await graph.run_turn(TripRequest.model_validate(broken), current_date=TODAY)).run
    assert not waiting.errors
    question, = waiting.pending_questions
    assert question.fields == ["trip.arrival.datetime"]
    components.place_agent.find.assert_not_called()
    patch = waiting.outputs["request_parser"].model_dump(mode="json")
    patch["trip"]["arrival"]["datetime"] = f"{start_date}T02:15:01Z"
    fixed = TripRequest.model_validate(patch)
    result = (await graph.run_turn(fixed, current_date=TODAY, previous=waiting, answer_raw="09:15",
                                   question_id=question.question_id, episode_id=question.episode_id)).run
    assert not result.errors
    planner_output = result.outputs["constraint_planner"]
    passed_to_b = components.place_agent.find.await_args.args[2]
    assert planner_output == passed_to_b == result.outputs["planning_input_builder"].time_constraints
    assert planner_output.days[0].activity_window.start.value == "09:16"
    components.destination_agent.select.assert_awaited_once()


@pytest.mark.anyio
async def test_hard_trip_boundaries_outside_soft_defaults_reach_handoff(graph_data):
    payload = fixture("trip_request")
    trip = payload["trip"]
    trip["arrival"]["datetime"] = f"{trip['start_date']}T08:14:01+07:00"
    trip["departure"]["datetime"] = f"{trip['end_date']}T21:05:59+07:00"
    payload["daily_preferences"] = []
    payload["meta"]["field_sources"].update({"trip.arrival.datetime": "user", "trip.departure.datetime": "user"})
    graph = build(graph_data, interactions_enabled=True, require_destination_timezone=True)
    result = (await graph.run_turn(TripRequest.model_validate(payload), current_date=TODAY)).run
    assert not result.errors
    times = result.outputs["constraint_planner"]
    assert times == result.outputs["planning_input_builder"].time_constraints
    assert times.days[0].activity_window.start.model_dump() == {"value": "08:15", "is_hard": True}
    assert times.days[-1].activity_window.end.model_dump() == {"value": "21:05", "is_hard": True}


@pytest.mark.anyio
@pytest.mark.parametrize("arrival,waiting", [("17:00:01Z", False), ("16:59:59Z", True)])
async def test_single_day_inferred_from_duration_and_local_midnight(graph_data, arrival, waiting):
    components, budget = graph_data
    payload = fixture("trip_request")
    start_date = date.fromisoformat(payload["trip"]["start_date"])
    prior_date = start_date - timedelta(days=1)
    payload["trip"].update(end_date=None, duration_days=None)
    payload["trip"]["arrival"]["datetime"] = f"{prior_date}T{arrival}"
    payload["trip"]["departure"]["datetime"] = f"{start_date}T10:19:59Z"
    payload["daily_preferences"] = []
    payload["meta"]["field_sources"].update({"trip.arrival.datetime": "user", "trip.departure.datetime": "user"})
    graph = build(graph_data, interactions_enabled=True, require_destination_timezone=True)
    request = apply_changes(TripRequest.model_validate(payload), RequestPatch(changes=[
        Change(path="trip.duration_days", value_json="1", decision="SPECIFIED"),
    ]), current_date=TODAY)
    assert request.trip.end_date == start_date
    run = (await graph.run_turn(request, current_date=TODAY)).run
    assert not run.errors
    if waiting:
        question, = run.pending_questions
        assert question.fields == ["trip.arrival.datetime"]
        components.place_agent.find.assert_not_called()
        budget.evaluate.assert_not_called()
    else:
        assert not run.pending_questions
        effective = components.place_agent.find.await_args.args[2]
        assert effective == budget.evaluate.await_args.args[0].time_constraints
        day, = effective.days
        assert day.date == start_date
        assert day.activity_window.end.value == "17:19"


@pytest.mark.anyio
async def test_b_revalidates_bound_scope_once_before_retrying_initial_b(graph_data):
    components, budget = graph_data
    original = components.place_agent.find.return_value
    components.destination_agent.select = AsyncMock(wraps=components.destination_agent.select)
    components.place_agent.find_initial = AsyncMock(side_effect=[
        InitialRecommendationResult(places=[], issues=[{
            "code": "SCOPE_METADATA_INVALID", "evidence": {"kind": "scope"},
        }]),
        InitialRecommendationResult(places=list(original), report=original.report),
    ])
    result = await start(build(graph_data, interactions_enabled=True, require_destination_timezone=True))
    assert not result.errors
    assert "planning_input_builder" in result.outputs
    assert components.destination_agent.select.await_count == components.place_agent.find_initial.await_count == 2
    assert len(result.interaction.scope_checks) == 1
    budget.evaluate.assert_awaited_once()


@pytest.mark.anyio
async def test_scope_revalidation_cannot_replace_the_user_destination(graph_data):
    components, budget = graph_data
    original = DestinationResult.model_validate(fixture("destination_result"))
    other = original.model_copy(deep=True)
    other.selected_region.city = "Another region"
    components.destination_agent.select = AsyncMock(side_effect=[original, other])
    components.place_agent.find_initial = AsyncMock(return_value=InitialRecommendationResult(places=[], issues=[{
        "code": "SCOPE_METADATA_INVALID", "evidence": {"kind": "scope"},
    }]))
    result = await start(build(graph_data, interactions_enabled=True, require_destination_timezone=True))
    assert result.interaction.phase == "BLOCKED_UPSTREAM"
    assert result.outputs["request_parser"].destination.city == original.selected_region.city
    assert result.errors[0].message.startswith("[destination_scope_changed]")
    assert "planning_input_builder" not in result.outputs
    budget.evaluate.assert_not_called()
    components.planning_engine.plan.assert_not_called()


@pytest.mark.anyio
async def test_b_waits_for_explicit_scope_approval_and_preserves_destination(graph_data):
    components, budget = graph_data
    original = components.place_agent.find.return_value
    components.place_agent.find_initial = AsyncMock(return_value=InitialRecommendationResult(
        places=list(original), report=original.report, issues=[{
            "code": "SCOPE_EXTENSION_REQUIRED",
            "evidence": {"kind": "scope", "proposed_area_ids": ["hue"]},
        }],
    ))
    graph = build(graph_data, interactions_enabled=True, require_destination_timezone=True)
    waiting = await start(graph)
    assert not waiting.errors
    question, = waiting.pending_questions
    assert question.interaction["issue"] == "SEARCH_SCOPE"
    assert waiting.interaction.approved_subarea_ids == []
    budget.evaluate.assert_not_called()
    approval = typed_answer(question, {"kind": "approve_scope", "area_ids": ["hue"]}, "approve_scope")
    result = (await graph.run_turn(current_date=TODAY, previous=waiting, answer=approval)).run
    assert not result.errors
    assert result.interaction.approved_subarea_ids == ["hue"]
    assert result.interaction.input_revision == 1
    assert result.state.artifacts.destination_result_id == waiting.state.artifacts.destination_result_id
    assert result.outputs["planning_input_builder"].request.destination == waiting.outputs["request_parser"].destination
    budget.evaluate.assert_awaited_once()


@pytest.mark.anyio
async def test_declined_scope_stays_closed_after_reload(graph_data):
    components, budget = graph_data
    original = components.place_agent.find.return_value
    components.place_agent.find_initial = AsyncMock(return_value=InitialRecommendationResult(
        places=list(original), report=original.report, issues=[{
            "code": "SCOPE_EXTENSION_REQUIRED",
            "evidence": {"kind": "scope", "proposed_area_ids": ["hue"]},
        }],
    ))
    graph = build(graph_data, interactions_enabled=True, require_destination_timezone=True)
    waiting = await start(graph)
    question, = waiting.pending_questions
    saved = GraphRun.model_validate_json(waiting.model_dump_json())
    turn = await graph.run_turn(current_date=TODAY, previous=saved,
                                answer=typed_answer(question, {"kind": "decline"}, "decline"))
    assert not turn.run.errors
    assert not turn.run.pending_questions
    assert turn.run.interaction.approved_subarea_ids == []
    assert turn.run.interaction.input_revision == waiting.interaction.input_revision
    assert turn.run.state.artifacts.destination_result_id == waiting.state.artifacts.destination_result_id
    components.place_agent.find_initial.assert_awaited_once()
    budget.evaluate.assert_awaited_once()


@pytest.mark.anyio
@pytest.mark.parametrize("confirm", [False, True])
async def test_ambiguous_identity_requires_explicit_choice_and_keeps_evidence(graph_data, confirm):
    components, budget = graph_data
    original = components.place_agent.find.return_value
    twins = [place.model_copy(update={"name": "Twin Museum"}) for place in original]
    components.place_agent.find_initial = AsyncMock(return_value=InitialRecommendationResult(
        places=twins, report=original.report, issues=[{
            "code": "UNRESOLVED_MUST_VISIT", "reference": "Twin Museum", "place_ids": ["required", "optional"],
            "evidence": {"kind": "reference", "reference": "Twin Museum"},
        }],
    ))
    graph = build(graph_data, interactions_enabled=True)
    request = TripRequest.model_validate(fixture("trip_request"))
    request.destination.must_visit = ["Twin Museum"]
    waiting = (await graph.run_turn(request, current_date=TODAY)).run
    question, = waiting.pending_questions
    assert question.interaction["issue"] == "MUST_VISIT_IDENTITY"
    assert question.interaction["evidence"]["match_ids"] == ["optional", "required"]
    forged = typed_answer(question, {"kind": "confirm_identity", "reference": "Twin Museum",
                                     "place_id": "outside-pool"}, "required")
    with pytest.raises(StaleTurn):
        await graph.run_turn(current_date=TODAY, previous=waiting, answer=forged)
    action = {"kind": "confirm_identity", "reference": "Twin Museum", "place_id": "required"} if confirm else {
        "kind": "unknown",
    }
    reply = typed_answer(question, action, "required" if confirm else "unknown")
    after = (await graph.run_turn(current_date=TODAY, previous=waiting, answer=reply)).run
    assert not after.errors and not after.pending_questions
    facts = after.interaction.budget_facts
    assert facts.must_visit_resolutions == ({"Twin Museum": "required"} if confirm else {})
    assert budget.evaluate.await_args.args[0].request.destination.must_visit == ["Twin Museum"]
    if confirm:
        assert facts.provenance["identity:Twin Museum"].answer_id == reply.answer_id
        assert budget.evaluate.await_args.args[0].must_visit_resolutions == {"Twin Museum": "required"}
    components.place_agent.find_initial.assert_awaited_once()


@pytest.mark.anyio
async def test_exact_conflict_waits_for_one_typed_answer_and_keeps_cap(graph_data):
    components, budget = graph_data
    evaluate = budget.evaluate.side_effect

    async def with_conflict(data):
        output = await evaluate(data)
        return output.model_validate(output.model_dump() | {
            "required_cost": {
                "basis": "GROUP", "budget_vnd": 100, "allowed_vnd": "100",
                "known_min_vnd": "101", "known_max_vnd": "101", "confirmed_min_vnd": "101",
                "unpriced_place_ids": [], "status": "ABOVE_ALLOWED_BUDGET",
            },
        })

    budget.evaluate.side_effect = with_conflict
    graph = build(graph_data, interactions_enabled=True, require_destination_timezone=True)
    waiting = await start(graph)
    assert not waiting.errors
    assert waiting.interaction.phase == "WAITING_USER"
    question, = waiting.pending_questions
    assert "101 VND" in question.question
    assert "planning_input_builder" not in waiting.outputs

    async def respond(revision):
        submitted = InteractionAnswer(question_id=question.question_id, expected_input_revision=revision,
                                      action={"kind": "decline"}, option_id="decline")
        answer = AnswerHistory(answer_id=uuid4(), question_id=question.question_id, episode_id=question.episode_id,
                               round=question.round, kind=question.kind, asked_fields=question.fields,
                               question=question.question, answer_raw="Giữ nguyên", resolved_fields=[],
                               declared_unknown_fields=[], interaction=submitted.model_dump(mode="json"))
        return (await graph.run_turn(current_date=TODAY, previous=waiting, answer=answer)).run

    with pytest.raises(StaleTurn):
        await respond(1)
    result = await respond(0)
    assert not result.errors
    assert result.outputs["planning_input_builder"].readiness == "USER_ACTION_REQUIRED"
    assert result.interaction.phase == "HANDOFF_BLOCKED"
    assert result.interaction.planning_question_round == 1
    assert result.state.artifacts.costed_candidates_id == waiting.state.artifacts.costed_candidates_id
    budget.evaluate.assert_awaited_once()
    components.planning_engine.plan.assert_not_called()


@pytest.mark.anyio
async def test_edit_with_same_evidence_rebinds_question_without_c_rerun(graph_data):
    components, budget = graph_data
    initial = budget.evaluate.side_effect

    async def evaluate(data):
        output = await initial(data)
        return output.model_validate(output.model_dump() | {"required_cost": {
            "basis": "GROUP", "budget_vnd": 100, "allowed_vnd": 100, "known_min_vnd": 101,
            "known_max_vnd": 101, "confirmed_min_vnd": 101, "unpriced_place_ids": [],
            "status": "ABOVE_ALLOWED_BUDGET",
        }})

    budget.evaluate.side_effect = evaluate
    graph = build(graph_data, interactions_enabled=True, require_destination_timezone=True)
    waiting = await start(graph)
    original, = waiting.pending_questions
    request = waiting.outputs["request_parser"].model_copy(deep=True)
    request.meta.field_decisions["budget.amount"] = "SPECIFIED"
    if request.meta.field_decisions == waiting.outputs["request_parser"].meta.field_decisions:
        request.meta.field_decisions.pop("budget.amount")
    changed = (await graph.run_turn(request, current_date=TODAY, previous=waiting,
                                   answer_raw="Xác nhận cách nhập ngân sách")).run
    rebound, = changed.pending_questions
    assert rebound.question_id == original.question_id and rebound.round == original.round
    assert rebound.interaction["input_revision"] == 1
    assert rebound.interaction["dependency_fingerprint"] == original.interaction["dependency_fingerprint"]
    assert changed.state.artifacts.costed_candidates_id == waiting.state.artifacts.costed_candidates_id
    stale = typed_answer(original, {"kind": "decline"}, "decline")
    with pytest.raises(StaleTurn):
        await graph.run_turn(current_date=TODAY, previous=changed, answer=stale)
    retained = typed_answer(rebound, {"kind": "decline"}, "decline")
    done = (await graph.run_turn(current_date=TODAY, previous=changed, answer=retained)).run
    assert done.outputs["planning_input_builder"].lineage.input_revision == 1
    components.place_agent.find.assert_awaited_once()
    budget.evaluate.assert_awaited_once()


@pytest.mark.anyio
@pytest.mark.parametrize(("mode", "verdict"), [
    ("ready", "READY"), ("unknown", "READY_WITH_WARNINGS"), ("empty", "INSUFFICIENT_DATA"),
])
async def test_graph_projects_terminal_readiness(graph_data, mode, verdict):
    components, budget = graph_data
    initial = budget.evaluate.side_effect
    request = TripRequest.model_validate(fixture("trip_request"))
    request.destination.must_visit = []
    if mode == "empty":
        components.place_agent.find.return_value = []
    else:
        components.place_agent.find.return_value = [candidate("independent")]

    async def evaluate(data):
        result = await initial(data)
        return result.model_validate(result.model_dump() | {
            "places": [evaluated(place, {"lunch": None if mode == "unknown" else 80},
                                 unknown=mode == "unknown") for place in data.places],
            "trip_budget": result.trip_budget.model_dump() | {
                "known_must_visit_min_per_person": 0, "warnings": [], "demand_counts": {"lunch": 1},
            },
            "required_cost": {"basis": "GROUP", "budget_vnd": 100, "allowed_vnd": 100,
                              "known_min_vnd": 0, "known_max_vnd": 0, "confirmed_min_vnd": 0,
                              "unpriced_place_ids": [], "status": "NO_KNOWN_OVERRUN"},
        })

    budget.evaluate.side_effect = evaluate
    graph = build(graph_data, interactions_enabled=True, require_destination_timezone=True)
    result = (await graph.run_turn(request, current_date=TODAY)).run
    assert not result.errors
    assert result.outputs["planning_input_builder"].readiness == verdict
    components.planning_engine.plan.assert_not_called()


@pytest.mark.anyio
async def test_supplement_updates_effective_pool_and_re_evaluates_c_once(graph_data):
    components, budget = graph_data
    evaluate = budget.evaluate.side_effect
    original_data = []

    async def with_gap(data):
        original_data.append(data)
        output = await evaluate(data)
        if len(data.places) < 3:
            output = output.model_validate(output.model_dump() | {"diagnostics": [{
                "code": "INSUFFICIENT_CANDIDATE_COVERAGE", "severity": "BLOCKER",
                "required": True, "group": "FOOD", "role": "lunch", "missing_slots": 1,
            }]})
        return output

    async def search(batch):
        return SupplementalSearchResult(
            operation_id=batch.operation_id, input_revision=batch.input_revision,
            pool_artifact_id=batch.pool_artifact_id, candidates=[candidate("third")],
            outcomes=[TargetOutcome(target_id=batch.targets[0].target_id, status="FOUND", place_ids=["third"])],
            usage={"catalog_queries": 1},
        )

    budget.evaluate.side_effect = with_gap
    components.place_agent.supplemental_capabilities = lambda: {(SearchPurpose.COVERAGE, "lunch")}
    components.place_agent.search_supplemental = AsyncMock(side_effect=search)
    graph = build(graph_data, interactions_enabled=True, require_destination_timezone=True)
    result = await start(graph)
    assert not result.errors
    handoff = result.outputs["planning_input_builder"]
    assert handoff.lineage.refs.candidates_id == result.state.artifacts.candidates_id
    assert [len(data.places) for data in original_data] == [2, 3]
    assert set(place.place_id for place in handoff.budget_evaluation.places) == {"required", "optional", "third"}
    components.place_agent.find.assert_awaited_once()
    components.place_agent.search_supplemental.assert_awaited_once()
    components.planning_engine.plan.assert_not_called()


@pytest.mark.anyio
async def test_a_persistent_supply_gap_gets_one_search_and_still_reaches_handoff(graph_data):
    components, budget = graph_data
    evaluate = budget.evaluate.side_effect

    async def with_gap(data):
        output = await evaluate(data)
        return output.model_validate(output.model_dump() | {"supply_gaps": [{
            "reason": "MISSING_CANDIDATES", "group": "SIGHTSEEING", "role": "visit",
            "price_unit": "VND_PER_PERSON_VISIT", "needed": 9, "available": 1, "missing": 8}]})

    async def search(batch):
        target, = batch.targets
        assert (target.purpose, target.role, target.requested_count) == (SearchPurpose.SUPPLY_GAP, "activities", 8)
        assert batch.popularity_cap >= 500
        return SupplementalSearchResult(
            operation_id=batch.operation_id, input_revision=batch.input_revision, pool_artifact_id=batch.pool_artifact_id,
            candidates=[candidate("third")], usage={"catalog_queries": 1}, outcomes=[{
                "target_id": target.target_id, "status": "PARTIAL", "place_ids": ["third"]}])

    budget.evaluate.side_effect = with_gap
    components.place_agent.supplemental_capabilities = lambda: {(SearchPurpose.SUPPLY_GAP, "activities")}
    components.place_agent.search_supplemental = AsyncMock(side_effect=search)
    result = await start(build(graph_data, interactions_enabled=True, require_destination_timezone=True))
    assert not result.errors
    components.place_agent.search_supplemental.assert_awaited_once()
    assert budget.evaluate.await_count == 2
    handoff = result.outputs["planning_input_builder"]
    assert "supply_gap:MISSING_CANDIDATES:visit:8" in handoff.warnings
    assert not any("QUOTA" in blocker for blocker in handoff.blockers)
    assert handoff.lineage.stop_reason != "QUOTA_EXHAUSTED"


@pytest.mark.anyio
async def test_empty_rescue_precedes_c_and_keeps_one_active_candidate_pool(graph_data):
    components, budget = graph_data
    components.place_agent.find.return_value = []
    components.place_agent.supplemental_capabilities = lambda: {(SearchPurpose.COVERAGE, "activities")}

    async def search(batch):
        target, = batch.targets
        assert target.diagnostic_keys == ["EMPTY_POOL"]
        budget.evaluate.assert_not_called()
        return SupplementalSearchResult(
            operation_id=batch.operation_id, input_revision=batch.input_revision, pool_artifact_id=batch.pool_artifact_id,
            candidates=[candidate("rescued")], outcomes=[{
                "target_id": target.target_id, "status": "FOUND", "place_ids": ["rescued"],
            }], usage={"catalog_queries": 1},
        )

    components.place_agent.search_supplemental = AsyncMock(side_effect=search)
    result = await start(build(graph_data, interactions_enabled=True, require_destination_timezone=True))
    assert not result.errors
    assert [row.place_id for row in result.outputs["planning_input_builder"].budget_evaluation.places] == ["rescued"]
    budget.evaluate.assert_awaited_once()
    components.place_agent.search_supplemental.assert_awaited_once()


@pytest.mark.anyio
@pytest.mark.parametrize("aliased", [True, False])
async def test_supplement_closes_target_without_slot_progress(graph_data, aliased):
    components, budget = graph_data
    original = budget.evaluate.side_effect
    components.place_agent.find.return_value[0].google_place_id = "canonical-external"
    added = candidate("duplicate-or-wrong-role")
    if aliased:
        added.google_place_id = "canonical-external"

    async def evaluate(data):
        value = await original(data)
        if not aliased and len(value.places) > 2:
            value.places[-1].group = Group.SIGHTSEEING
        return value.model_validate(value.model_dump() | {"diagnostics": [{
            "code": "INSUFFICIENT_CANDIDATE_COVERAGE", "severity": "BLOCKER",
            "required": True, "group": "FOOD", "role": "lunch", "missing_slots": 1,
        }]})

    async def search(batch):
        return SupplementalSearchResult(
            operation_id=batch.operation_id, input_revision=batch.input_revision, pool_artifact_id=batch.pool_artifact_id,
            candidates=[added], outcomes=[{
                "target_id": batch.targets[0].target_id, "status": "FOUND", "place_ids": [added.place_id],
            }], usage={"catalog_queries": 1},
        )

    budget.evaluate.side_effect = evaluate
    components.place_agent.supplemental_capabilities = lambda: {(SearchPurpose.COVERAGE, "lunch")}
    components.place_agent.search_supplemental = AsyncMock(side_effect=search)
    result = await start(build(graph_data, interactions_enabled=True, require_destination_timezone=True))
    assert not result.errors
    assert result.outputs["planning_input_builder"].lineage.stop_reason == "NO_PROGRESS"
    assert budget.evaluate.await_count == (1 if aliased else 2)
    components.place_agent.search_supplemental.assert_awaited_once()


@pytest.mark.anyio
async def test_price_confirmation_reuses_a_planner_and_b_and_re_evaluates_only_c(graph_data):
    from ai.agents.budget.contracts import PublishedPrice

    components, budget = graph_data
    initial = budget.evaluate.side_effect
    tariff = PublishedPrice.model_validate(published_payload(requires_conditions=True))

    async def evaluate(data):
        output = await initial(data)
        item = output.places[0]
        confirmation = data.price_selections.get(item.place_id)
        item.published_price = tariff
        if not confirmation or not confirmation.conditions_confirmed:
            output = output.model_validate(output.model_dump() | {"diagnostics": [{
                "code": "PRICE_UNAVAILABLE", "severity": "BLOCKER", "required": True, "group": "FOOD",
                "role": "lunch", "place_ids": [item.place_id], "facts_to_confirm": ["conditions_confirmed"],
            }]})
        return output

    budget.evaluate.side_effect = evaluate
    graph = build(graph_data, interactions_enabled=True, require_destination_timezone=True)
    waiting = await start(graph)
    question, = waiting.pending_questions
    assert question.interaction["issue"] == "PRICE_FACTS"
    option = next(choice for choice in question.interaction["options"] if choice["option_id"] == "confirm_conditions")
    answer = typed_answer(question, option["action"], option["option_id"])
    done = (await graph.run_turn(current_date=TODAY, previous=waiting, answer=answer)).run
    assert not done.errors
    assert done.interaction.input_revision == 1
    assert done.state.artifacts.candidates_id == waiting.state.artifacts.candidates_id
    assert done.state.artifacts.time_constraints_id == waiting.state.artifacts.time_constraints_id
    assert done.state.artifacts.costed_candidates_id != waiting.state.artifacts.costed_candidates_id
    assert done.outputs["planning_input_builder"].lineage.refs.costed_candidates_id == done.state.artifacts.costed_candidates_id
    assert budget.evaluate.await_count == 2
    assert budget.evaluate.await_args.args[0].price_selections["required"].conditions_confirmed
    components.place_agent.find.assert_awaited_once()
    components.planning_engine.plan.assert_not_called()


@pytest.mark.anyio
async def test_child_age_question_is_not_reissued_after_decline_or_input_edit(graph_data):
    from ai.agents.budget.contracts import BudgetDiagnostic, PublishedPrice
    from test_budget_published_conditions import ha_long_tariff

    _, budget = graph_data
    initial = budget.evaluate.side_effect
    tariff = PublishedPrice.model_validate(ha_long_tariff())

    async def evaluate(data):
        output = await initial(data)
        item = output.places[0]
        item.published_price = tariff
        item.warnings.append("published_child_ages_required")
        output.diagnostics.append(BudgetDiagnostic(
            code="PRICE_UNAVAILABLE", severity="BLOCKER", required=True, place_ids=[item.place_id],
            facts_to_confirm=["children_ages"],
        ))
        return output

    budget.evaluate.side_effect = evaluate
    # The ticket question is the fallback once trip collection has no rounds left.
    graph = build(graph_data, interactions_enabled=True, require_destination_timezone=True,
                  clarification_policy=ClarificationPolicy(max_clarification_rounds=0))
    request = TripRequest.model_validate(fixture("trip_request"))
    request.travelers.children = 1
    waiting = (await graph.run_turn(request, current_date=TODAY)).run
    question, = waiting.pending_questions
    assert question.fields == ["travelers.children_ages"]
    saved = GraphRun.model_validate_json(waiting.model_dump_json())
    assert saved.interaction.child_ages_asked
    unchanged = await graph.run_turn(saved.outputs["request_parser"], current_date=TODAY, previous=saved,
                                     answer_raw="Giữ thông tin chuyến đi")
    assert unchanged.run.pending_questions == saved.pending_questions
    assert question.question not in unchanged.reply
    answer = typed_answer(question, {"kind": "unknown"}, "unknown")
    done = (await graph.run_turn(current_date=TODAY, previous=saved, answer=answer)).run
    assert not done.pending_questions

    edited = done.outputs["request_parser"].model_copy(deep=True)
    edited.travelers.children = 2
    revised = (await graph.run_turn(edited, previous=done, current_date=TODAY, answer_raw="Đổi thành hai trẻ")).run
    assert revised.interaction.input_revision > saved.interaction.input_revision
    assert not revised.pending_questions

    graph.child_ages_asked = True
    fresh = (await graph.run_turn(request, current_date=TODAY)).run
    assert not fresh.pending_questions


@pytest.mark.anyio
@pytest.mark.parametrize("modes", [None, ["đi bộ", "xe đạp"], ["helicopter"]])
async def test_routed_chat_asks_for_one_supported_transport(graph_data, modes):
    graph = build(graph_data, interactions_enabled=True, execute_handoff=True)
    request = TripRequest.model_validate(fixture("trip_request"))
    request.preferences.transport_modes = modes
    first = (await graph.run_turn(request, current_date=TODAY)).run
    question, = first.pending_questions
    assert question.fields == ["preferences.transport_modes"]
    assert first.solver_input is None
    _, budget = graph_data
    budget.evaluate.assert_not_called()


@pytest.mark.anyio
@pytest.mark.parametrize("reply,remaining", [("Có", []), ("Không", ["required"])])
async def test_shared_ticket_recovery_uses_explicit_confirmation(graph_data, reply, remaining):
    components, budget = graph_data
    evaluate = budget.evaluate.side_effect

    async def shared_cost(data):
        result = await evaluate(data)
        item = next(item for item in result.places if item.place_id == "required")
        item.must_visit = "required" in data.request.destination.must_visit
        item.shared_product_key = "paired-entry"
        item.warnings = [*item.warnings, "published_shared_purchase_required"]
        item.source_urls = ["https://example.com/pass"]
        return result

    async def places(request, *args, **kwargs):
        return [candidate("required"), candidate("optional", .98)]

    components.place_agent.find.side_effect = places
    budget.evaluate.side_effect = shared_cost
    graph = build(graph_data, interactions_enabled=True, execute_handoff=True)
    request = TripRequest.model_validate(fixture("trip_request"))
    request.destination.must_visit = ["required"]
    turn = await graph.run_turn(request, current_date=TODAY)
    assert turn.error is None
    first = turn.run
    question, = first.pending_questions
    assert first.planning_outcome == "shared_purchase_unsupported"
    assert first.solver_input is None and first.final_result is None
    assert question.constraint_proposal.current_values == {"destination.must_visit": ["required"]}
    assert question.constraint_proposal.reason == "shared_purchase_unsupported"
    handoff = first.outputs["planning_input_builder"]
    exclusion, = handoff.shared_purchase_exclusions
    assert exclusion.required and exclusion.product_key == "paired-entry" and exclusion.source_urls

    restored = GraphRun.model_validate_json(first.model_dump_json())
    result = (await graph.run_turn(request, previous=restored, answer=proposal_answer(question, reply, not remaining), current_date=TODAY,
                                   episode_id=question.episode_id, question_id=question.question_id)).run
    assert result.outputs["request_parser"].destination.must_visit == remaining
    assert result.answers_history[-1].constraint_confirmed is (not remaining)
    if remaining:
        assert result.state.status == "awaiting_relaxation" and result.final_result is None
        assert result.planning_outcome == "shared_purchase_unsupported"
    else:
        assert result.planning_outcome != "shared_purchase_unsupported"


@pytest.mark.anyio
async def test_shared_ticket_offer_can_confirm_a_separate_catalog_price(graph_data):
    from ai.agents.budget.contracts import PriceSelection, PublishedPrice, Unit
    from ai.agents.budget.prices import resolve_published_price

    components, budget = graph_data
    evaluate = budget.evaluate.side_effect
    place = candidate("required").model_copy(update={"category": "museum", "types": ["museum"]})
    components.place_agent.find.side_effect = None
    components.place_agent.find.return_value = [place]
    payload = published_payload(unit=Unit.VISIT, service_scope="monument_pass",
                                shared_cost_key="paired-entry", requires_conditions=True)
    payload["resolution"]["conditional_rates"] = [{
        "min_vnd": 20_000, "max_vnd": 20_000, "currency": "VND", "unit": Unit.VISIT,
        "price_status": "VERIFIED_PRICE", "conditions": ["Single venue entry"],
        "source_urls": ["https://example.com/single"], "service_scope": "admission",
    }]
    published = PublishedPrice.model_validate(payload)

    async def with_tariff(data):
        evaluation = await evaluate(data)
        item, = evaluation.places
        selection = (data.price_selections or {}).get(item.place_id, PriceSelection())
        price = resolve_published_price(published, item.place_id, "museum", Unit.VISIT, selection, 0, 2, required=True)
        evaluation.places = [type(item).model_validate(
            item.model_dump() | price.model_dump() | {"must_visit": True, "price_selection": selection}
        )]
        return evaluation

    budget.evaluate.side_effect = with_tariff
    graph = build(graph_data, interactions_enabled=True, execute_handoff=True)
    request = TripRequest.model_validate(fixture("trip_request"))
    request.destination.must_visit = ["required"]
    first = (await graph.run_turn(request, current_date=TODAY)).run
    assert first.pending_questions, (first.state.status, first.errors, first.planning_outcome,
                                     first.interaction.decision, first.history[-2:])
    question, = first.pending_questions
    assert first.final_result is None
    assert question.kind == "planning_interaction"
    option = next(option for option in question.interaction["options"]
                  if option["option_id"] == "standalone_ticket_0")
    assert "vé riêng" in option["label"]
    answer = typed_answer(question, option["action"], option["option_id"])
    revised = (await graph.run_turn(previous=first, current_date=TODAY,
        question_id=question.question_id, episode_id=question.episode_id, answer=answer)).run
    assert revised.outputs["request_parser"].destination.must_visit == ["required"]
    item, = revised.outputs["budget_module"].places
    assert item.price_status == "VERIFIED_PRICE" and item.shared_cost_key is None
    assert item.price_min == 20_000
    assert revised.planning_outcome != "shared_purchase_unsupported"


@pytest.mark.anyio
@pytest.mark.parametrize('interactions', [False, True])
async def test_collection_order_is_independent_of_domain_interactions(graph_data, interactions):
    from test_intent_action_pr2 import partial_destination

    graph = build(graph_data, interactions_enabled=interactions, execute_handoff=True)
    request = partial_destination()
    request.preferences.transport_modes = None
    request.budget.includes = ['local_transport']
    first = (await graph.run_turn(request, current_date=TODAY)).run
    choice, = first.pending_questions
    assert choice.kind == 'destination_choice'
    option = choice.options[0]
    answer = AnswerHistory(answer_id=uuid4(), question_id=choice.question_id, episode_id=choice.episode_id,
        round=choice.round, kind=choice.kind, asked_fields=choice.fields, question=choice.question,
        answer_raw=option.option_id, selected_option_id=option.option_id, resolved_fields=['destination.city'],
        declared_unknown_fields=[])
    second = (await graph.run_turn(request, previous=first, current_date=TODAY, answer=answer)).run
    question, = second.pending_questions
    assert question.kind == 'trip_request'
    assert question.fields[0] == 'trip.duration_days'
    assert not {'trip.start_date', 'trip.end_date'}.intersection(question.fields)
    assert 'preferences.transport_modes' in question.fields
    assert 'constraint_planner' not in second.visits
    graph_data[0].place_agent.find.assert_not_called()
    graph_data[1].evaluate.assert_not_called()
