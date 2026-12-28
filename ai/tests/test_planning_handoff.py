"""Offline scores and graph boundaries. External provider results use test fixtures."""
import asyncio
from datetime import date
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from ai.agents.budget.contracts import BudgetEvaluation, EvaluatedPlace, Rating, RequiredCostAssessment, TripBudget
from ai.agents.recommendation.agent import RecommendationResult
from ai.workflows.planning.graph_workflow import GraphRun, LangGraphOrchestrator
from ai.workflows.planning.mock_workflow import fixture, mock_components
from ai.workflows.planning.planning_handoff import PlanningHandoff
from ai.workflows.planning.score_aggregation import ScoreWeights, aggregate_scores, normalize_place_score
from ai.workflows.turns import StaleTurn
from shared.contracts import AnswerHistory, Finding, PlaceCandidate, RecommendationReport, TimeConstraints, TripRequest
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


def test_budget_required_visit_checks_typical_service_duration():
    from types import SimpleNamespace
    from ai.agents.budget.coverage import must_visit_availability
    from shared.contracts import OpeningHours, VisitDuration

    times = TimeConstraints.model_validate(fixture("time_constraints"))
    place = candidate("required", must=True)
    place.hours_known = True
    place.always_open = False
    place.visit_duration = VisitDuration(min_minutes=20, typical_minutes=40, max_minutes=60, source="fixture")
    place.opening_hours = OpeningHours.model_validate({
        "timezone": place.opening_hours.timezone, "special_hours": [],
        "weekly_schedule": [{"weekday": weekday, "open": "10:00", "close": "10:30", "is_closed": False}
                            for weekday in range(1, 8)],
    })
    item = evaluated(place, {"visit": 80}, group="SIGHTSEEING")
    reason = must_visit_availability(SimpleNamespace(time_constraints=times), item, "visit", 0)
    assert reason.code == "MUST_VISIT_UNAVAILABLE"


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
    result = aggregate_scores(places, 1.1, ScoreWeights(place_weight=.6, budget_weight=.4))
    assert result == aggregate_scores(reversed(places), 1.1, ScoreWeights(place_weight=.6, budget_weight=.4))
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
    ratings = {p.place_id: p.ratings for p in aggregate_scores(places, 1.1, ScoreWeights(place_weight=.6, budget_weight=.4))}
    for key in ('unknown', 'legacy', 'missing', 'invalid'):
        assert all(r.final_score is r.final_rank is None and r.final_status == 'INSUFFICIENT_DATA' for r in ratings[key])
    assert ratings['valid'][0].final_rank == 1 and ratings['valid'][0].final_score == 100


@pytest.fixture
def graph_data(monkeypatch):
    # Solver/interaction fixtures stay offline; road-provider behavior has its own HTTP tests.
    from ai.planning.routing_matrix import HaversineRoutingMatrix

    monkeypatch.setattr('ai.planning.handoff_adapter.OSRMRoutingMatrix', HaversineRoutingMatrix)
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


def test_missing_lodging_inventory_does_not_reask_default_nights(graph_data):
    from ai.agents.budget.contracts import BudgetDiagnostic, Group
    from ai.workflows.planning.budget_interactions import budget_questions
    graph = build(graph_data)
    run = execute(graph)
    data = graph._budget_input(run, run.outputs)
    evaluation = run.outputs['budget_module'].model_copy(deep=True)
    evaluation.diagnostics = [BudgetDiagnostic(
        code='MISSING_CANDIDATES', severity='BLOCKER', required=True,
        group=Group.ACCOMMODATION, role='night', facts_to_confirm=['lodging_inventory'])]
    original = evaluation.model_dump()
    drafts = budget_questions(run.state.request_id, 0, evaluation, data)
    assert data.confirmed_nights == 2
    assert all('accommodation_nights' not in draft.question.fields for draft in drafts)
    assert evaluation.model_dump() == original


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
    assert 'unresolved_day_endpoints' not in handoff.engine_blockers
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


def test_handoff_without_lodging_rejects_derived_amount_and_score_tampering(graph_data):
    handoff = execute(build(graph_data)).outputs["planning_input_builder"]
    payload = handoff.model_dump(mode="json")
    payload.pop("lodging", None)
    assert PlanningHandoff.model_validate(payload).lodging is None
    with pytest.raises(ValueError, match="group budget differs"):
        PlanningHandoff.model_validate(payload | {"total_group_budget_vnd": handoff.total_group_budget_vnd + 1})
    payload["scores"][0]["ratings"][0]["final_score"] = 0
    with pytest.raises(ValueError, match="scores differ"):
        PlanningHandoff.model_validate(payload)


def test_named_reference_requires_an_unambiguous_match_or_explicit_binding(graph_data):
    from ai.agents.budget.contracts import BudgetInput
    from ai.planning.place_references import resolve_budget_must_visits

    handoff = execute(build(graph_data)).outputs["planning_input_builder"]
    request = handoff.request.model_copy(deep=True)
    request.destination.must_visit = ["Twin Museum"]
    first = candidate("one").model_copy(update={"name": "Twin Museum"})
    second = candidate("two").model_copy(update={"name": "Twin Museum"})
    other = candidate("other")
    data = BudgetInput(request=request, destination=handoff.destination, time_constraints=handoff.time_constraints,
                       places=[first, second, other])
    assert resolve_budget_must_visits(data) == {"Twin Museum": None}
    resolved = BudgetInput.model_validate(data.model_dump() | {"must_visit_resolutions": {"Twin Museum": "two"}})
    assert resolve_budget_must_visits(resolved) == {"Twin Museum": "two"}
    with pytest.raises(ValueError, match="does not match"):
        BudgetInput.model_validate(data.model_dump() | {"must_visit_resolutions": {"Twin Museum": "other"}})
    request.destination.must_visit = []
    request.meta.field_sources["destination.must_visit"] = "user"
    stale = candidate("old-required", must=True)
    cleared = BudgetInput(request=request, destination=handoff.destination, time_constraints=handoff.time_constraints,
                          places=[stale], must_visit_resolutions={})
    assert resolve_budget_must_visits(cleared) == {}


def test_untyped_hard_condition_blocks_the_public_handoff_adapter(graph_data):
    from ai.planning.configuration import default_optimization, default_solver_config, default_weights
    from ai.planning.handoff_adapter import build_planning_input
    from shared.contracts import AdditionalConstraint

    handoff = execute(build(graph_data)).outputs["planning_input_builder"]
    handoff.request.additional_constraints.append(AdditionalConstraint(
        type="accessibility", description="Verified wheelchair access", is_hard=True))
    with pytest.raises(ApplicationError) as error:
        build_planning_input(handoff, weights=default_weights(), optimization=default_optimization(),
                             solver_config=default_solver_config())
    assert error.value.code == "hard_requirement_unsupported"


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
    run = execute(build(graph_data, execute_handoff=True))
    handoff = run.outputs['planning_input_builder']
    assert handoff.readiness == 'INSUFFICIENT_DATA'
    assert run.planning_outcome == 'blocked'
    assert run.state.status == 'awaiting_relaxation'
    assert run.solver_input is run.final_result is None
    assert not run.attempts
    assert 'must_visit_price_unknown:required' in handoff.blockers
    assert handoff.must_visit_place_ids == ['required']
    assert all(r.final_rank is None for score in handoff.scores for r in score.ratings)


def test_road_routing_failure_preserves_agent_artifacts_and_does_not_publish_a_plan(graph_data):
    calls = []

    def unavailable(mode):
        calls.append(mode)
        raise ApplicationError('road_routing_failed', 'Road service unavailable', retryable=True)

    graph = build(graph_data, routing_provider_factory=unavailable)
    run = execute(graph)
    artifacts = dict(run.artifacts)
    # The readiness gate is exercised elsewhere; isolate the routing failure here.
    run.outputs['planning_input_builder'] = run.outputs['planning_input_builder'].model_copy(
        update={'readiness': 'READY', 'blockers': [], 'conflicts': [], 'engine_blockers': []})
    outputs = dict(run.outputs)
    result = asyncio.run(graph._chat_handoff({'run': run, 'handoff_deadline': None}))
    run = result['run']
    assert calls == ['motorbike']
    assert run.state.status == 'awaiting_relaxation'
    assert run.explanation == 'Road service unavailable'
    assert run.solver_input is run.final_result is None
    assert run.artifacts == artifacts and run.outputs == outputs
    assert not run.attempts


@pytest.mark.parametrize("pin_id,kind", [
    ("island", "island"),
    ("curated-nha_trang-02f76cb310d2", "natural_feature"),
    ("curated-nha_trang-27ddb9849192", "natural_feature"),
    ("curated-nha_trang-e361dbcd55ae", "natural_feature"),
])
def test_cafe_and_map_pins_do_not_become_meals_or_fake_road_stops(graph_data, pin_id, kind):
    from ai.planning.configuration import default_optimization, default_solver_config, default_weights
    from ai.planning.handoff_adapter import build_planning_input
    from ai.planning.road_routing import UnroutablePlace
    from ai.planning.routing_matrix import HaversineRoutingMatrix

    components, agent = graph_data
    pool = components.place_agent.find.return_value
    cafe = candidate("required", must=True).model_copy(update={"category": "restaurant", "types": ["restaurant"]})
    pin = candidate(pin_id).model_copy(update={"category": "nature_scenery", "types": [kind]})
    optional = candidate("optional").model_copy(update={"category": "restaurant", "types": ["restaurant"]})
    components.place_agent.find.return_value = RecommendationResult([cafe, pin, optional], pool.report)
    evaluate = agent.evaluate.side_effect

    async def evaluate_cafe(data):
        output = await evaluate(data)
        unknown = kind == "island"
        output.places = [evaluated(cafe, {"cafe": 80}), evaluated(pin, {"nature_scenery": None if unknown else 80},
                         group="SIGHTSEEING", unknown=unknown), evaluated(optional, {"lunch": 80})]
        output.trip_budget.known_must_visit_min_per_person = 0
        return output

    agent.evaluate.side_effect = evaluate_cafe
    handoff = execute(build(graph_data)).outputs["planning_input_builder"]
    provider = Mock()
    calls = []

    def route(points):
        calls.append(set(points))
        if "optional" in points:
            raise UnroutablePlace("optional")
        return HaversineRoutingMatrix(mode="motorbike").build(points)

    provider.build.side_effect = route
    params = dict(weights=default_weights(), optimization=default_optimization(),
                  solver_config=default_solver_config(), routing_provider=provider)
    p = build_planning_input(handoff, **params)
    assert calls == [{"optional", "required"}, {"required"}]
    assert p.routing_omissions == ["optional"]
    assert p.candidate_exclusions["optional"] == "road_route_unavailable"
    assert p.candidate_exclusions[pin_id] == "map_only"
    assert p.routing_quality.confidence == ("LOW" if p.routing_quality.estimated_pairs else "HIGH")
    assert [marker.place_id for marker in p.map_only_places] == [pin_id]
    place, = p.candidate_places
    assert place.activity_role == "visit" and "cafe" in place.types and place.meal_scores is None
    provider.build.side_effect = UnroutablePlace("required")
    with pytest.raises(ApplicationError, match="required"):
        build_planning_input(handoff, **params)


@pytest.mark.parametrize("key,kind", [
    ("curated-nha_trang-27ddb9849192", "natural_feature"),
    ("seed-nha_trang-hon-mun", "island"),
])
def test_separate_road_access_keeps_original_pin_and_respects_shared_ticket(graph_data, key, kind):
    from ai.planning.configuration import default_optimization, default_solver_config, default_weights
    from ai.planning.handoff_adapter import build_planning_input
    from ai.planning.routing_matrix import HaversineRoutingMatrix
    from shared.contracts import RoadAccess

    components, agent = graph_data
    pool = components.place_agent.find.return_value
    stop = candidate("required", must=True)
    pin = candidate(key).model_copy(update={"category": "nature_scenery", "types": [kind]})
    pin.location.road_access = RoadAccess(latitude=12.2, longitude=109.2, label="Bến thử nghiệm")
    original = (pin.location.latitude, pin.location.longitude)
    components.place_agent.find.return_value = RecommendationResult([stop, pin], pool.report)
    evaluate = agent.evaluate.side_effect
    shared = kind == "island"

    async def budget(data):
        output = await evaluate(data)
        item = evaluated(pin, {"nature_scenery": None if shared else 85}, group="SIGHTSEEING",
                         unknown=shared, warnings=["published_shared_purchase_required"] if shared else [])
        output.places = [evaluated(stop, {"lunch": 80}), item]
        output.trip_budget.known_must_visit_min_per_person = 0
        return output

    agent.evaluate.side_effect = budget
    handoff = execute(build(graph_data)).outputs["planning_input_builder"]
    provider = Mock(wraps=HaversineRoutingMatrix(mode="motorbike"))
    params = dict(weights=default_weights(), optimization=default_optimization(),
                  solver_config=default_solver_config(), routing_provider=provider)
    if shared:
        ordinary = build_planning_input(handoff, **params)
        assert [p.place_id for p in ordinary.map_only_places] == [key]
        assert key not in provider.build.call_args.args[0]
        handoff.request.trip.departure.location = pin.location.road_access.label
    planning = build_planning_input(handoff, **params)
    assert provider.build.call_args.args[0][key] == (12.2, 109.2)
    assert planning.road_access_points[key] == pin.location.road_access
    assert not planning.map_only_places
    visits = {p.place_id: p for p in planning.candidate_places}
    if shared:
        assert key not in visits
        assert planning.time_constraints.days[-1].end_location_id == key
    else:
        assert (visits[key].latitude, visits[key].longitude) == original


def test_adapter_transfers_different_final_scores_per_meal(graph_data):
    from ai.planning.configuration import default_optimization, default_solver_config, default_weights
    from ai.planning.handoff_adapter import build_planning_input

    components, agent = graph_data
    pool = components.place_agent.find.return_value
    restaurant = candidate("required", must=True).model_copy(update={"category": "restaurant", "types": ["restaurant"]})
    components.place_agent.find.return_value = RecommendationResult([restaurant], pool.report)
    evaluate = agent.evaluate.side_effect

    async def evaluate_meals(data):
        output = await evaluate(data)
        output.places = [evaluated(restaurant, {"lunch": 80, "dinner": 25})]
        output.trip_budget.known_must_visit_min_per_person = 0
        return output

    agent.evaluate.side_effect = evaluate_meals
    request = TripRequest.model_validate(fixture("trip_request"))
    request.preferences.interests = ["restaurant"]
    result = execute(build(graph_data, score_weights=ScoreWeights(place_weight=.6, budget_weight=.4)), request)
    handoff = result.outputs["planning_input_builder"]
    p = build_planning_input(handoff, weights=default_weights(), optimization=default_optimization(),
                             solver_config=default_solver_config())
    place, = p.candidate_places
    assert place.meal_scores == {"lunch": 88, "dinner": 66}
    assert place.place_id in p.must_visit_place_ids


def test_museum_interest_survives_catalog_handoff_and_real_planning(graph_data, monkeypatch):
    from ai.agents.recommendation import agent as recommendation
    from ai.agents.budget.contracts import Unit
    from ai.agents.recommendation.contracts import GooglePlace
    from ai.config import AISettings
    from ai.planning.configuration import default_optimization, default_solver_config, default_weights
    from ai.planning.engine import CPSATPlanningEngine
    from ai.planning.handoff_adapter import build_planning_input
    from ai.planning.validator import ItineraryValidator
    from shared.contracts import InterestConstraint
    from shared.taxonomy import Taxonomy
    from test_taxonomy import update_interests

    components, budget_agent = graph_data
    source = candidate("museum-secondary")
    museum = GooglePlace(
        place_id=source.place_id, name="Bảo tàng thử nghiệm", location=source.location, types=("tourist_attraction",),
        primary_type="culture_history", taxonomy_tags=("culture_history", "museum"), business_status="OPERATIONAL",
        rating=4.5, user_rating_count=50, opening_hours=source.opening_hours, hours_known=True, always_open=False,
        price_level=None, visit_duration=source.visit_duration,
    )
    catalog = Mock(
        embedding_status=AsyncMock(return_value=(True, None)), fetch_references=AsyncMock(return_value=[]),
        activity_supply=AsyncMock(return_value={"culture_history": {"museum": 1}}),
        fetch_candidates_by_taxonomy=AsyncMock(side_effect=lambda city, timezone, taxonomy, **kw:
                                              [museum] if taxonomy == "museum" else []),
    )
    place_agent = recommendation.GoogleRecommendationAgent(AISettings(), catalog=catalog)

    async def propose_groups(llm, prompt, data, schema, validate):
        if schema is recommendation.CatalogQueryPlan:
            assert "museum" in data["taxonomy"]
            return validate({"groups": [
                {"taxonomy": taxonomy, "priority": .5, "origin": origin, "evidence_priorities": [.5],
                 "queries": [taxonomy]}
                for taxonomy, origin in [("restaurant", "default"), ("photo_spot", "inferred")]
            ]})
        return {}

    async def find(request, destination, time_constraints, **options):
        return await place_agent._find(None, None, request, destination.selected_region, time_constraints.days, 8, set())

    original_evaluation = budget_agent.evaluate.side_effect

    async def evaluate_museum(data):
        output = await original_evaluation(data)
        place, = data.places
        item = evaluated(place, {"culture_history": 80}, group="SIGHTSEEING")
        output.places = [item.model_copy(update={"price_unit": Unit.VISIT})]
        output.trip_budget.known_must_visit_min_per_person = 0
        return output

    monkeypatch.setattr(recommendation, "structured", propose_groups)
    components.place_agent.find = AsyncMock(side_effect=find)
    budget_agent.evaluate.side_effect = evaluate_museum
    request = TripRequest.model_validate(fixture("trip_request"))
    request.trip.lodging_required = False
    request.destination.must_visit = []
    request.destination.avoid_places = []
    request.budget.includes = ["attraction_tickets"]
    request = update_interests(request, [{"text": "bảo tàng", "is_hard": True}, "nature"])
    run = execute(build(graph_data), request)
    assert not run.errors, run.errors
    handoff = PlanningHandoff.model_validate_json(run.outputs["planning_input_builder"].model_dump_json())
    catalog_place, = run.outputs["place_agent"]
    assert catalog_place.category == "museum"
    assert catalog_place.primary_taxonomy == "culture_history"
    assert catalog_place.suitability.matched_interests == ["museum"]
    assert catalog_place.recommendation.score.relevance == .8

    planning = build_planning_input(handoff, weights=default_weights(), optimization=default_optimization(),
                                    solver_config=default_solver_config())
    assert planning.must_visit_place_ids == []
    assert planning.candidate_places[0].taxonomy_tags == ["culture_history", "museum"]
    result = CPSATPlanningEngine().solve(planning)
    museum_day, = [day.day for day in result.itinerary.days for activity in day.activities
                   if activity.place_id == museum.place_id]
    validator = ItineraryValidator()
    assert validator.check(result.itinerary, planning, metrics=result.metrics).validation.is_valid
    legacy = handoff.model_copy(deep=True)
    legacy.request.preferences.taxonomy_interests = []
    legacy.time_constraints.required_interests = []
    legacy.time_constraints.days[museum_day - 1].preferences.append(
        InterestConstraint(value="bảo tàng", is_hard=True),
    )
    replay = build_planning_input(legacy, weights=default_weights(), optimization=default_optimization(),
                                  solver_config=default_solver_config())
    assert replay.interest_types["bảo tàng"] == ["museum"]
    replay_result = CPSATPlanningEngine().solve(replay)
    assert validator.check(replay_result.itinerary, replay, metrics=replay_result.metrics).validation.is_valid
    planning.candidate_places[0].taxonomy_tags = [Taxonomy.culture_history]
    broken = validator.check(result.itinerary, planning)
    assert any("Hard trip interest is not served" in finding.message for finding in broken.validation.violations)
    assert CPSATPlanningEngine().solve(planning).native_status == "INFEASIBLE"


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


@pytest.mark.parametrize('declined', [False, True])
def test_chat_missing_group_budget_is_a_question_not_a_route_request(graph_data, declined):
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
        request['meta'].setdefault('field_decisions', {})['budget.' + field] = (
            'DECLINED' if declined else 'UNASKED')
    composer = MockLLMAdapter([])
    turn = chat(build(graph_data), 'Lập lịch', planning_call(), composer=composer,
                seed=TripRequest.model_validate(request))
    assert not turn.run.errors
    assert not composer.requests
    if declined:
        assert turn.request.budget.amount is None
        assert turn.request.budget.scope is None
        assert 'budget.amount' not in turn.request.meta.field_sources
        assert turn.tool_status == 'HANDOFF_READY'
        assert not turn.run.pending_questions
        assert 'per_person_budget_unavailable' not in turn.run.outputs['planning_input_builder'].blockers
        assert turn.request.meta.field_decisions['budget.amount'] == 'DECLINED'
        assert turn.handoff_id
    else:
        assert turn.request.budget.amount is None and turn.request.budget.scope is None
        assert turn.tool_status == 'NEEDS_INPUT', turn.run.errors
        assert turn.run.pending_questions[0].fields == ['budget.amount', 'budget.scope']
        assert turn.reply.endswith(turn.run.pending_questions[0].question)
        assert not turn.handoff_id


@pytest.fixture
def chat_replan_request(graph_data):
    components, agent = graph_data
    restaurant = candidate("restaurant").model_copy(update={"category": "restaurant", "types": ["restaurant"]})
    components.place_agent.find.return_value = [restaurant]
    windows = fixture("time_constraints")
    for day in windows["days"]:
        day["meal_windows"] = []
        day["preferences"] = []
        day["target_activity_count"]["min"] = {"value": 0, "is_hard": False}
        day["rest_minutes"] = {"value": 0, "is_hard": False}
        day["start_location_id"] = day["end_location_id"] = None
    components.constraint_planner.build = AsyncMock(return_value=TimeConstraints.model_validate(windows))
    evaluate = agent.evaluate.side_effect

    async def evaluate_pool(data):
        output = await evaluate(data)
        output.places = [evaluated(place, {"dinner": 80}) for place in data.places]
        output.trip_budget.known_must_visit_min_per_person = 0
        return output

    agent.evaluate.side_effect = evaluate_pool
    request = TripRequest.model_validate(fixture("trip_request"))
    request.trip.lodging_required = False
    request.destination.must_visit = []
    request.destination.avoid_places = []
    request.budget.includes = ["food"]
    return request


def test_undated_handoff_displays_saved_timing_note(graph_data, chat_replan_request):
    request = chat_replan_request
    request.trip.start_date = request.trip.end_date = None
    request.trip.timing_note = 'những ngày cuối năm'
    components, _ = graph_data
    for day in components.constraint_planner.build.return_value.days:
        day.date = None
    graph = build(graph_data, execute_handoff=True)
    run = asyncio.run(graph.run_turn(request, current_date=date(2026, 11, 4))).run
    assert run.planning_outcome == 'completed', run.explanation
    assert 'Thời gian dự kiến · những ngày cuối năm' in run.outputs['explainer']
    assert [day.date for day in run.final_result.days] == [None] * request.trip.duration_days


def test_budget_guidance_reaches_planning_input_as_advice(graph_data, chat_replan_request):
    from shared.contracts import BudgetGuidance, CostRange

    _, agent = graph_data
    evaluate = agent.evaluate.side_effect

    async def with_guidance(data):
        result = await evaluate(data)
        amount = data.request.budget.amount
        result.trip_budget.guidance = BudgetGuidance(
            profile="utilization", target_group_vnd=CostRange(min=(9 * amount + 9) // 10, max=amount))
        return result

    agent.evaluate.side_effect = with_guidance
    graph = build(graph_data, execute_handoff=True)
    run = asyncio.run(graph.run_turn(chat_replan_request, current_date=date(2026, 11, 4))).run
    assert run.planning_outcome == "completed", run.explanation
    assert run.solver_input.budget_guidance == run.outputs["planning_input_builder"].budget_evaluation.trip_budget.guidance
    assert run.solver_input.budget.amount == chat_replan_request.budget.amount
    assert run.final_result.summary.total_cost.max < run.solver_input.budget_guidance.target_group_vnd.min


@pytest.mark.parametrize("add_candidate", [True, False])
@pytest.mark.parametrize("interactions_enabled", [True, False])
def test_chat_infeasible_expands_pool_only_if_there_are_new_candidates(
        graph_data, chat_replan_request, add_candidate, interactions_enabled):
    components, agent = graph_data
    restaurant, = components.place_agent.find.return_value
    alternative = candidate("alternative")
    components.place_agent.find.side_effect = [[restaurant], [alternative] if add_candidate else [restaurant]]
    day = components.constraint_planner.build.return_value.days[0]
    day.target_activity_count.min.value = 1
    day.target_activity_count.min.is_hard = True
    graph = build(graph_data, execute_handoff=True, interactions_enabled=interactions_enabled)
    run = asyncio.run(graph.run_turn(chat_replan_request, current_date=date(2026, 11, 4))).run
    assert bool(run.interaction) == interactions_enabled
    assert not run.errors
    assert run.repair_rounds == 1
    assert components.place_agent.find.call_args.kwargs["exclude_place_ids"] == ["restaurant"]
    initial, refresh = components.place_agent.find.await_args_list
    assert refresh.kwargs["max_candidates"] == initial.kwargs["max_candidates"]
    assert run.outputs["request_parser"].budget == chat_replan_request.budget
    if add_candidate:
        assert run.planning_outcome == "completed", run.explanation
        assert [attempt.result for attempt in run.attempts] == ["infeasible", "accepted"]
        assert any(detail.startswith("candidate_shortage:") for detail in run.attempts[0].violations)
        assert any(activity.place_id == "alternative" for activity in run.final_result.days[0].activities)
        assert [place.place_id for place in run.outputs["place_agent"]] == ["restaurant", "alternative"]
        assert agent.evaluate.await_count == 2
    else:
        assert run.planning_outcome == "infeasible"
        assert run.planning_failure_code == "candidate_shortage"
        assert run.outputs["planning_engine"].status == "infeasible"
        assert run.final_result is None
        assert len(run.attempts) == agent.evaluate.await_count == 1
    assert GraphRun.model_validate_json(run.model_dump_json()).state == run.state


@pytest.mark.parametrize("add_candidate", [True, False])
def test_chat_solver_shortage_dispatches_only_the_diagnostic_slot(graph_data, chat_replan_request, add_candidate):
    from ai.schemas.interaction_contracts import SearchPurpose, SearchUsage, SupplementalSearchResult, TargetOutcome

    components, budget = graph_data
    day = components.constraint_planner.build.return_value.days[0]
    day.target_activity_count.min.value = 1
    day.target_activity_count.min.is_hard = True
    components.place_agent.supplemental_capabilities = lambda: {(SearchPurpose.COVERAGE, "activities")}
    components.place_agent.supplemental_usage = lambda count: SearchUsage(catalog_queries=count)
    alternative = candidate("alternative")

    async def search(batch):
        target, = batch.targets
        assert target.role == "activities" and target.date == day.date
        assert target.diagnostic_keys == ["candidate_shortage"]
        assert "restaurant" in target.excluded_place_ids
        return SupplementalSearchResult(
            operation_id=batch.operation_id, input_revision=batch.input_revision,
            pool_artifact_id=batch.pool_artifact_id, candidates=[alternative] if add_candidate else [],
            outcomes=[TargetOutcome(target_id=target.target_id, status="FOUND" if add_candidate else "NO_MATCH",
                                    place_ids=["alternative"] if add_candidate else [],
                                    reason_code=None if add_candidate else "NO_ELIGIBLE_MATCH")],
            usage=SearchUsage(catalog_queries=1),
        )

    components.place_agent.search_supplemental = AsyncMock(side_effect=search)
    graph = build(graph_data, execute_handoff=True, interactions_enabled=True)
    run = asyncio.run(graph.run_turn(chat_replan_request, current_date=date(2026, 11, 4))).run
    assert not run.errors
    assert components.place_agent.find.await_count == components.place_agent.search_supplemental.await_count == 1
    assert len(run.interaction.search_charges) == 1
    if add_candidate:
        assert [attempt.result for attempt in run.attempts] == ["infeasible", "accepted"]
        assert any(activity.place_id == "alternative" for activity in run.final_result.days[0].activities)
        assert budget.evaluate.await_count == 2
    else:
        assert run.planning_failure_code == "candidate_shortage"
        assert run.final_result is None and budget.evaluate.await_count == 1


@pytest.mark.parametrize("found", [True, False])
def test_optional_breakfast_search_or_confirmation(graph_data, chat_replan_request, found):
    from ai.schemas.interaction_contracts import SearchPurpose, SearchUsage, SupplementalSearchResult, TargetOutcome
    from shared.contracts import AnswerHistory, MealWindow

    components, agent = graph_data
    times = components.constraint_planner.build.return_value
    day = times.days[0]
    day.meal_windows = [MealWindow(type="breakfast", start="08:00", end="10:00", duration_minutes=25, required=False)]
    restaurant, = components.place_agent.find.return_value
    alternative = restaurant.model_copy(update={"place_id": "breakfast-provider", "name": "Distinct breakfast venue",
                                                "google_place_id": None, "always_open": True})
    evaluate = agent.evaluate.side_effect

    async def evaluate_pool(data):
        result = await evaluate(data)
        result.places = [evaluated(place, {"breakfast": 80} if place.place_id == alternative.place_id else {"dinner": 80})
                         for place in data.places]
        return result

    async def search(batch):
        target, = batch.targets
        assert target.role == "breakfast" and restaurant.place_id in target.excluded_place_ids
        return SupplementalSearchResult(
            operation_id=batch.operation_id, input_revision=batch.input_revision, pool_artifact_id=batch.pool_artifact_id,
            candidates=[alternative] if found else [], usage=SearchUsage(catalog_queries=1),
            outcomes=[TargetOutcome(target_id=target.target_id, status="FOUND" if found else "NO_MATCH",
                                    place_ids=[alternative.place_id] if found else [],
                                    reason_code=None if found else "NO_ELIGIBLE_MATCH")],
        )

    async def build_times(request, *_args, **_kwargs):
        result = times.model_copy(deep=True)
        if request.omitted_meals:
            result.days[0].meal_windows = []
        return result

    components.constraint_planner.build.side_effect = build_times
    agent.evaluate.side_effect = evaluate_pool
    components.place_agent.supplemental_capabilities = lambda: {(SearchPurpose.COVERAGE, "breakfast")}
    components.place_agent.supplemental_usage = lambda count: SearchUsage(catalog_queries=count)
    components.place_agent.search_supplemental = AsyncMock(side_effect=search)
    graph = build(graph_data, execute_handoff=True, interactions_enabled=True)
    today = date(2026, 11, 4)
    run = asyncio.run(graph.run_turn(chat_replan_request, current_date=today)).run
    assert not run.errors
    assert run.repair_rounds == 1, [(v.rule, v.message, v.actual, v.expected)
                                    for v in run.outputs["validator"].violations]
    components.place_agent.search_supplemental.assert_awaited_once()
    if found:
        assert run.final_result is not None
        assert any(a.place_id == alternative.place_id for a in run.final_result.days[0].activities)
    else:
        assert run.final_result is None and run.state.status == "clarifying"
        question, = run.pending_questions
        proposal = question.constraint_proposal
        assert proposal.proposed_values == {"omitted_meals": [{"role": "breakfast", "day": 1}]}
        pending = GraphRun.model_validate_json(run.model_dump_json())
        answer = AnswerHistory(answer_id=uuid4(), question_id=question.question_id, episode_id=question.episode_id,
                               kind=question.kind, round=question.round, asked_fields=question.fields, question=question.question,
                               answer_raw="Có", resolved_fields=question.fields, declared_unknown_fields=[],
                               confirmed_proposal_id=proposal.proposal_id, constraint_confirmed=True)
        resumed = asyncio.run(graph.run_turn(chat_replan_request, current_date=today, previous=pending, answer=answer,
                                             question_id=question.question_id, episode_id=question.episode_id)).run
        assert resumed.final_result is not None, resumed.explanation


def test_chat_solver_timeout_retries_with_new_seed_and_stops_after_two_rounds(
        graph_data, chat_replan_request, monkeypatch):
    from ai.planning import engine, handoff_adapter

    original = engine.extract_itinerary
    adapt = Mock(wraps=handoff_adapter.build_planning_input)
    monkeypatch.setattr(handoff_adapter, "build_planning_input", adapt)
    monkeypatch.setattr(engine, "extract_itinerary", lambda built, solver, _: original(built, solver, "UNKNOWN"))
    run = execute(build(graph_data, execute_handoff=True), chat_replan_request)
    assert run.planning_outcome == "timeout"
    assert run.final_result is None
    assert run.repair_rounds == run.retries == 2
    assert [attempt.random_seed for attempt in run.attempts] == [42, 43, 44]
    assert len({attempt.itinerary_id for attempt in run.attempts}) == 3
    assert graph_data[0].place_agent.find.await_count == 1
    assert adapt.call_count == 1


def test_chat_returns_to_constraint_planner_after_a_time_violation(graph_data, chat_replan_request, monkeypatch):
    from ai.planning.validator import ItineraryValidator

    original = ItineraryValidator.validate

    async def invalid_time(self, itinerary, planning_input):
        result = await original(self, itinerary, planning_input)
        return result.model_copy(update={"is_valid": False, "suggested_action": "fail", "violations": [
            Finding(type="test", rule="day_end_window", severity="hard", message="Hard day boundary exceeded"),
        ]})

    monkeypatch.setattr(ItineraryValidator, "validate", invalid_time)
    run = execute(build(graph_data, execute_handoff=True), chat_replan_request)
    assert run.planning_outcome == "validation_failed"
    assert run.final_result is None and len(run.attempts) == 1
    assert graph_data[0].constraint_planner.build.await_count == 2
    assert graph_data[0].place_agent.find.await_count == 1


@pytest.mark.parametrize("mode", ["exception", "reject"])
def test_chat_distinguishes_validator_exception_from_rejection(graph_data, chat_replan_request, monkeypatch, mode):
    from ai.planning.validator import ItineraryValidator
    from ai.tools.itinerary.result import project_result

    original = ItineraryValidator.validate

    async def fail(self, itinerary, planning_input):
        if mode == "exception":
            raise RuntimeError("validator failed to execute")
        result = await original(self, itinerary, planning_input)
        return result.model_copy(update={"is_valid": False, "suggested_action": "fail", "violations": [
            Finding(type="test", rule="overlap", severity="hard", message="Activities overlap"),
        ]})

    monkeypatch.setattr(ItineraryValidator, "validate", fail)
    graph = build(graph_data, execute_handoff=True)
    turn = asyncio.run(graph.run_turn(chat_replan_request, current_date=date(2026, 11, 4)))
    run = turn.run
    assert (run.planning_outcome, run.planning_failure_code) == (
        ("error", "validator_exception") if mode == "exception" else ("validation_failed", "validation_rejected"))
    assert not run.final_result and run.repair_rounds == 0
    assert graph_data[0].place_agent.find.await_count == 1
    result = project_result(turn)
    assert (result.status, result.error_code) == (
        ("FAILED", "validator_exception") if mode == "exception" else ("AWAITING_RELAXATION", None))


@pytest.mark.anyio
@pytest.mark.parametrize("confirmed", [True, False])
async def test_chat_changes_hard_budget_only_with_explicit_confirmation(graph_data, chat_replan_request, confirmed):
    _, agent = graph_data
    request = chat_replan_request
    request.destination.must_visit = ["restaurant"]
    evaluate = agent.evaluate.side_effect
    minimum = 4_000_000

    async def evaluate_cost(data):
        result = await evaluate(data)
        amount = data.request.budget.amount
        result.required_cost = RequiredCostAssessment(
            basis="GROUP", budget_vnd=amount, allowed_vnd=amount, known_min_vnd=minimum,
            known_max_vnd=minimum, confirmed_min_vnd=minimum, unpriced_place_ids=[],
            status="ABOVE_ALLOWED_BUDGET" if amount < minimum else "NO_KNOWN_OVERRUN",
        )
        return result

    agent.evaluate.side_effect = evaluate_cost
    graph = build(graph_data, execute_handoff=True)
    today = date(2026, 11, 4)
    initial = (await graph.run_turn(request, current_date=today)).run
    question, = initial.pending_questions
    proposal = question.constraint_proposal
    assert proposal.current_values == {"budget.amount": request.budget.amount}
    assert proposal.proposed_values == {"budget.amount": minimum}
    assert initial.outputs["request_parser"].budget.amount == request.budget.amount
    assert initial.final_result is None and not initial.attempts

    answer = AnswerHistory(answer_id=uuid4(), question_id=question.question_id, episode_id=question.episode_id,
        kind=question.kind, round=question.round, asked_fields=question.fields, question=question.question,
        answer_raw="Có" if confirmed else "Không", resolved_fields=question.fields if confirmed else [],
        declared_unknown_fields=[], confirmed_proposal_id=proposal.proposal_id, constraint_confirmed=confirmed)
    result = (await graph.run_turn(request, previous=initial, current_date=today, answer=answer,
                                   question_id=question.question_id, episode_id=question.episode_id)).run
    assert result.outputs["request_parser"].budget.amount == (minimum if confirmed else request.budget.amount)
    assert not result.pending_questions
