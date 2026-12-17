"""Offline scores and graph boundaries. External provider results use test fixtures."""
import asyncio
from datetime import date
from unittest.mock import AsyncMock, Mock

import pytest

from ai.agents.budget.contracts import BudgetEvaluation, EvaluatedPlace, Rating, TripBudget
from ai.agents.recommendation.agent import RecommendationResult
from ai.orchestration.graph_workflow import GraphRun, LangGraphOrchestrator
from ai.orchestration.mock_workflow import fixture, mock_components
from ai.orchestration.planning_handoff import PlanningHandoff
from ai.orchestration.score_aggregation import ScoreWeights, aggregate_scores, normalize_place_score
from ai.orchestration.turns import StaleTurn
from shared.contracts import PlaceCandidate, RecommendationReport, TripRequest
from shared.errors import ApplicationError


def candidate(key, score=1.018, *, must=False):
    payload = fixture('place_candidates')[0]
    payload.update(place_id=key, name=key, source={'type': 'user_requested' if must else 'agent_suggested'})
    if score is not None:
        payload['recommendation'] = dict(
            score=dict(quality=.8, popularity=.8, relevance=.8, availability=1,
                       base_score=.918, bonus=.1, place_score=score),
            indoor_outdoor='unknown', suitable_time_slots=[], group_suitability=[], confidence=.7,
        )
    return PlaceCandidate.model_validate(payload)


def evaluated(place, budgets, *, unknown=False, group='FOOD', warnings=()):
    price = {} if unknown else dict(price_status='VERIFIED', price_min=10, price_max=20,
                                    confidence=1, price_unit='VND_PER_PERSON_MEAL')
    return EvaluatedPlace(
        **price, place_id=place.place_id, candidate=place, group=group,
        place_score=place.recommendation.score.place_score if place.recommendation else None,
        must_visit=place.source.type == 'user_requested', warnings=list(warnings),
        budget_status='UNKNOWN_PRICE' if unknown else 'WITHIN_REFERENCE',
        ratings=[Rating(role=role, reference_budget=25, budget_score=budget, budget_rank=1 if budget is not None else None,
                        budget_status='UNKNOWN_PRICE' if unknown else 'WITHIN_REFERENCE')
                 for role, budget in budgets.items()],
    )


def test_normalize_against_configured_place_ceiling():
    assert normalize_place_score(.95314, 1.1) == pytest.approx(86.649090909)
    assert normalize_place_score(1.018, 1.1) == pytest.approx(92.545454545)
    assert normalize_place_score(1.018, 1.2) == pytest.approx(84.833333333)
    assert normalize_place_score(1, 1.1) < normalize_place_score(1.018, 1.1) < 100
    assert normalize_place_score(1.1, 1.1) == 100
    for invalid in (None, -.1, 1.5, float('inf'), float('nan')):
        assert normalize_place_score(invalid, 1.1) is None


def test_ranking_separates_roles_and_groups_and_preserves_upstream():
    places = [evaluated(candidate('b'), {'lunch': 80, 'dinner': 25}),
              evaluated(candidate('a'), {'lunch': 80, 'dinner': 50}),
              evaluated(candidate('high-dinner', .98), {'lunch': 50, 'dinner': 100}),
              evaluated(candidate('other-group'), {'lunch': 100}, group='SIGHTSEEING')]
    before = [p.model_dump_json() for p in places]
    result = aggregate_scores(places, 1.1, ScoreWeights())
    assert result == aggregate_scores(reversed(places), 1.1, ScoreWeights())
    indexed = {p.place_id: {r.role: r for r in p.ratings} for p in result}
    assert indexed['a']['lunch'].final_score == pytest.approx(.6 * (1.018 / 1.1 * 100) + .4 * 80)
    assert (indexed['a']['lunch'].final_rank, indexed['b']['lunch'].final_rank) == (1, 2)
    assert (indexed['high-dinner']['dinner'].final_rank, indexed['a']['dinner'].final_rank) == (1, 2)
    assert indexed['other-group']['lunch'].final_rank == 1
    assert [p.model_dump_json() for p in places] == before


@pytest.mark.parametrize('weights', [(.8, .3), (-.1, 1.1), (float('nan'), .4), (1, .000001)])
def test_reject_invalid_weights(weights):
    with pytest.raises(ValueError):
        ScoreWeights(place_weight=weights[0], budget_weight=weights[1])


def test_configured_weights_keep_sub_display_precision():
    places = [evaluated(candidate('a', 1), {'lunch': 60}),
              evaluated(candidate('z', 1.0000000000001), {'lunch': 60})]
    a, z = aggregate_scores(places, 1.1, ScoreWeights(place_weight=.75, budget_weight=.25))
    assert a.ratings[0].final_score == pytest.approx(.75 * (1 / 1.1 * 100) + .25 * 60)
    assert z.ratings[0].final_rank == 1 and z.ratings[0].final_score > a.ratings[0].final_score


def test_unknown_missing_or_invalid_score_is_not_ranked():
    places = [evaluated(candidate('unknown', must=True), {'lunch': 100}, unknown=True),
              evaluated(candidate('legacy', None), {'lunch': 100}),
              evaluated(candidate('missing'), {'lunch': None, 'dinner': -1}),
              evaluated(candidate('invalid'), {'lunch': 101}),
              evaluated(candidate('valid', 1.1), {'lunch': 100})]
    ratings = {p.place_id: p.ratings for p in aggregate_scores(places, 1.1, ScoreWeights())}
    for key in ('unknown', 'legacy', 'missing', 'invalid'):
        assert all(r.final_score is r.final_rank is None and r.final_status == 'INSUFFICIENT_DATA' for r in ratings[key])
    assert ratings['valid'][0].final_rank == 1 and ratings['valid'][0].final_score == 100


@pytest.fixture
def graph_data():
    components = mock_components()
    components.budget_module.estimate = AsyncMock(side_effect=AssertionError('mock budget called'))
    components.planning_engine.plan = AsyncMock(side_effect=AssertionError('engine called'))
    places = [candidate('required', must=True), candidate('optional', .98)]
    report = RecommendationReport(exhausted=True, request_count=1, request_limit=2, pool_size=2,
                                  quotas={'food': 2}, exhausted_groups=['food'], warnings=['embedding_fallback'])
    components.place_agent.find = AsyncMock(return_value=RecommendationResult(places, report))

    async def evaluate(data):
        return BudgetEvaluation(metadata_version='unit-test', recommendation_report=data.recommendation_report,
            places=[evaluated(p, {'lunch': 80 if p.place_id == 'required' else None},
                              unknown=p.place_id == 'optional', warnings=['price_evidence']) for p in data.places],
            trip_budget=TripBudget(party_size=2, amount_basis='GROUP', total_per_person=10,
                included_groups=['FOOD'], group_budgets={'FOOD': 10}, unallocated_per_person=0,
                transport_reserve_per_person=0, accommodation_nights=2, demand_counts={'lunch': 1, 'cafe': 1},
                known_must_visit_min_per_person=50, preference={'priorities': [], 'days': [], 'lodging_nights': 2,
                    'special_needs': []}, spending_strategy={'weights': []}, references=[],
                warnings=['budget_preferences_fallback', 'must_visit_minimum_above_total_budget']), llm_calls={})

    budget_agent = Mock(evaluate=AsyncMock(side_effect=evaluate))
    return components, budget_agent


def build(graph_data, **kwargs):
    components, budget_agent = graph_data
    return LangGraphOrchestrator(components, budget_agent=budget_agent, defaults=fixture('planner_defaults'), **kwargs)


def execute(graph, request=None, **kwargs):
    return asyncio.run(graph.run(request or TripRequest.model_validate(fixture('trip_request')),
                                 current_date=date(2026, 11, 4), **kwargs))


def test_handoff_keeps_warnings_and_both_agent_contracts(graph_data):
    graph = build(graph_data)
    request = TripRequest.model_validate(fixture('trip_request'))
    request.destination.must_visit = ['required', 'unresolved']
    request.destination.avoid_places = ['excluded']
    run = execute(graph, request)
    assert not run.errors
    outputs = run.outputs
    handoff = outputs['planning_input_builder']
    assert isinstance(handoff, PlanningHandoff)
    assert handoff.trip_id == run.state.trip_id
    assert handoff.budget_evaluation == outputs['budget_module']
    assert handoff.request == outputs['request_parser']
    assert handoff.request.destination.avoid_places == ['excluded']
    assert handoff.time_constraints == outputs['constraint_planner']
    assert handoff.must_visit_place_ids == ['required']
    assert handoff.readiness == 'USER_ACTION_REQUIRED'
    assert 'must_visit_minimum_above_allowed_budget' in handoff.conflicts
    assert 'unresolved_must_visit:unresolved' in handoff.conflicts
    assert {p.place_id: p.candidate for p in handoff.budget_evaluation.places} == {p.place_id: p for p in outputs['place_agent']}
    assert set(handoff.warnings) >= {'embedding_fallback', 'budget_preferences_fallback',
                                     'optional:price_evidence', 'missing_candidates_for_role:cafe'}
    assert 'missing_travel_time_matrix' in handoff.engine_blockers
    assert run.final_result is None and 'planning_engine' not in outputs
    components, budget_agent = graph_data
    components.planning_engine.plan.assert_not_called()
    components.budget_module.estimate.assert_not_called()
    budget_agent.evaluate.assert_awaited_once()
    assert PlanningHandoff.model_validate(run.artifacts[run.state.artifacts.planning_input_id]) == handoff
    assert GraphRun.model_validate_json(run.model_dump_json()) == run


@pytest.mark.parametrize('stop_after, calls_before', [('place_agent', 0), ('budget_module', 1)])
def test_serialized_checkpoint_resumes_at_the_next_stage(graph_data, stop_after, calls_before):
    checkpoint = execute(build(graph_data, stop_after=stop_after))
    restored = GraphRun.model_validate_json(checkpoint.model_dump_json())
    request = restored.outputs['request_parser']
    components, budget_agent = graph_data
    assert budget_agent.evaluate.await_count == calls_before
    complete = execute(build(graph_data), request, previous=restored)
    assert not complete.errors
    assert 'planning_input_builder' in complete.outputs
    assert complete.state.artifacts.candidates_id == checkpoint.state.artifacts.candidates_id
    components.place_agent.find.assert_awaited_once()
    budget_agent.evaluate.assert_awaited_once()


def test_changed_request_rebuilds_and_refuses_implicit_stale_resume(graph_data):
    graph = build(graph_data)
    original = execute(graph)
    request = original.outputs['request_parser'].model_copy(deep=True)
    request.budget.amount = 800000
    with pytest.raises(StaleTurn):
        execute(graph, request, previous=original)
    updated = execute(graph, request, previous=original, answer_raw='Change budget')
    assert not updated.errors
    assert updated.outputs['planning_input_builder'].request.budget.amount == 800000
    for key in ('candidates_id', 'costed_candidates_id', 'planning_input_id'):
        artifact = getattr(original.state.artifacts, key)
        assert getattr(updated.state.artifacts, key) != artifact
        assert updated.artifacts[artifact] == original.artifacts[artifact]
    assert graph_data[1].evaluate.await_count == 2


def test_changing_aggregation_weights_reuses_both_agent_artifacts(graph_data):
    original = execute(build(graph_data))
    weights = ScoreWeights(place_weight=.3, budget_weight=.7)
    graph = build(graph_data, score_weights=weights)
    updated = execute(graph, original.outputs['request_parser'], previous=original)
    assert not updated.errors
    assert updated.state.artifacts.costed_candidates_id == original.state.artifacts.costed_candidates_id
    assert updated.state.artifacts.planning_input_id != original.state.artifacts.planning_input_id
    assert updated.outputs['planning_input_builder'].score_weights == weights
    graph_data[0].place_agent.find.assert_awaited_once()
    graph_data[1].evaluate.assert_awaited_once()


def test_same_checkpoint_is_idempotent(graph_data):
    graph = build(graph_data)
    original = execute(graph)
    resumed = execute(graph, original.outputs['request_parser'], previous=original)
    assert resumed.state.status == original.state.status == 'planning'
    assert resumed.state.artifacts == original.state.artifacts
    assert resumed.outputs == original.outputs
    graph_data[1].evaluate.assert_awaited_once()


def test_missing_required_price_keeps_candidate_and_blocks_handoff_readiness(graph_data):
    _, agent = graph_data
    evaluate = agent.evaluate.side_effect

    async def missing_price(data):
        result = await evaluate(data)
        required = data.places[0]
        result.places[0] = evaluated(required, {'lunch': None}, unknown=True,
                                     warnings=['must_visit_price_unknown'])
        result.trip_budget.known_must_visit_min_per_person = 0
        result.trip_budget.warnings.remove('must_visit_minimum_above_total_budget')
        return result

    agent.evaluate.side_effect = missing_price
    handoff = execute(build(graph_data)).outputs['planning_input_builder']
    assert handoff.readiness == 'INSUFFICIENT_DATA'
    assert 'must_visit_price_unknown:required' in handoff.blockers
    assert handoff.must_visit_place_ids == ['required']
    assert all(r.final_rank is None for score in handoff.scores for r in score.ratings)


def test_unrecognized_included_budget_category_blocks_readiness(graph_data):
    _, agent = graph_data
    evaluate = agent.evaluate.side_effect

    async def unknown_scope(data):
        result = await evaluate(data)
        result.trip_budget.known_must_visit_min_per_person = 0
        result.trip_budget.warnings = ['unsupported_budget_category:attraction_tickets']
        return result

    agent.evaluate.side_effect = unknown_scope
    request = TripRequest.model_validate(fixture('trip_request'))
    request.budget.includes = ['food', 'attraction_tickets']
    handoff = execute(build(graph_data), request).outputs['planning_input_builder']
    assert handoff.readiness == 'INSUFFICIENT_DATA'
    assert 'unresolved_included_budget_category:attraction_tickets' in handoff.blockers
    assert 'unsupported_budget_category:attraction_tickets' in handoff.warnings


def test_budget_provider_error_preserves_checkpoint_and_skips_aggregation(graph_data):
    _, agent = graph_data
    agent.evaluate.side_effect = ApplicationError('external_api_error', 'Catalog failed', retryable=True)
    run = execute(build(graph_data))
    assert run.state.status == 'failed' and run.errors[0].retryable
    assert run.errors[0].step == 'budget_module'
    assert run.state.artifacts.candidates_id and not run.state.artifacts.costed_candidates_id
    assert 'planning_input_builder' not in run.outputs


def test_chat_blocked_handoff_is_not_composed_as_a_schedule(graph_data):
    from orchestrator_support import chat, planning_call, MockLLMAdapter
    composer = MockLLMAdapter([])
    turn = chat(build(graph_data), 'Lập lịch', planning_call(), composer=composer,
                seed=TripRequest.model_validate(fixture('trip_request')))
    assert turn.tool_status == 'BLOCKED' and turn.handoff_id
    assert turn.run.outputs['planning_input_builder'].conflicts
    assert not composer.requests and not turn.run.final_result
    graph_data[0].planning_engine.plan.assert_not_awaited()


def test_chat_missing_group_budget_is_a_question_not_a_route_request(graph_data):
    from orchestrator_support import chat, planning_call, MockLLMAdapter
    _, agent = graph_data
    evaluate = agent.evaluate.side_effect

    async def no_budget(data):
        evaluation = await evaluate(data)
        evaluation.trip_budget.total_per_person = None
        return evaluation

    agent.evaluate.side_effect = no_budget
    request = fixture('trip_request')
    for field in ('amount', 'scope'):
        request['budget'][field] = None
        request['meta']['field_sources'].pop('budget.' + field, None)
    composer = MockLLMAdapter([])
    turn = chat(build(graph_data), 'Lập lịch', planning_call(), composer=composer,
                seed=TripRequest.model_validate(request))
    assert turn.tool_status == 'NEEDS_INPUT', turn.run.errors
    assert turn.run.pending_questions[0].fields == ['budget.amount', 'budget.scope']
    assert turn.reply.endswith(turn.run.pending_questions[0].question)
    assert not turn.handoff_id and not composer.requests
