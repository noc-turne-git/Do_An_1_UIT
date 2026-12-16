from datetime import date, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from ai.agents.budget.contracts import Group
from ai.orchestration.graph_workflow import GraphRun
from ai.orchestration.interaction_contracts import (
    InitialRecommendationResult, InteractionAnswer, SearchPurpose, SupplementalSearchResult, TargetOutcome,
)
from ai.orchestration.mock_workflow import fixture
from ai.orchestration.turns import StaleTurn
from shared.contracts import AnswerHistory, Destination, DestinationResult, TripRequest
from test_planning_handoff import build, candidate, evaluated, graph_data
from test_budget_prices import published_payload


TODAY = date(2026, 11, 4)


@pytest.fixture
def anyio_backend():
    return "asyncio"


async def start(graph):
    request = TripRequest.model_validate(fixture("trip_request"))
    return (await graph.run_turn(request, current_date=TODAY)).run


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
    assert second.state.artifacts.candidates_id != refs.candidates_id
    assert second.outputs["planning_input_builder"].request.budget.amount == request.budget.amount
    assert refs.planning_input_id in second.artifacts
    components, budget = graph_data
    components.planning_engine.plan.assert_not_called()
    assert components.place_agent.find.await_count == budget.evaluate.await_count == 2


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
