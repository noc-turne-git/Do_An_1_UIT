"""Exercise the real optimizer, validator, graph continuation and storage offline."""
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from ai.agents.budget.contracts import BudgetEvaluation, TripBudget, Unit
from ai.agents.recommendation.agent import RecommendationResult
from ai.workflows.planning.mock_workflow import fixture, mock_components
from ai.planning.engine import CPSATPlanningEngine
from ai.planning.validator import ItineraryValidator
from app.api.auth import get_current_user_id
from app.core.config import Settings
from app.db.session import get_session
from app.main import create_app
from app.services.workflow_factory import CatalogGraph, get_graph_orchestrator, AcceptedSummary, StructuredInput
from shared.contracts import RecommendationReport
from support import confirmed_trip_request
from test_database import seed
from test_planning_handoff import candidate, evaluated


def graph():
    components = mock_components()
    components.request_parser = StructuredInput()
    places = [candidate('park-a', must=True), candidate('park-b', .9)]
    report = RecommendationReport(exhausted=False, request_count=1, request_limit=2, pool_size=2,
                                  quotas={'park': 2}, exhausted_groups=[], warnings=[])
    components.place_agent.find = AsyncMock(return_value=RecommendationResult(places, report))
    components.planning_engine = CPSATPlanningEngine()
    components.validator = ItineraryValidator()
    components.explainer = AcceptedSummary()

    async def evaluate(data):
        prices = [evaluated(place, {'visit': 80}, group='SIGHTSEEING') for place in data.places]
        for price in prices:
            price.price_unit = Unit.VISIT
        return BudgetEvaluation(metadata_version='test', recommendation_report=data.recommendation_report,
            places=prices, trip_budget=TripBudget(party_size=2, amount_basis='GROUP', total_per_person=1500000,
                included_groups=['SIGHTSEEING'], group_budgets={'SIGHTSEEING': 1500000}, unallocated_per_person=0,
                transport_reserve_per_person=0, accommodation_nights=0, demand_counts={'visit': 1},
                known_must_visit_min_per_person=10, preference={'priorities': [], 'days': [], 'lodging_nights': 0,
                    'special_needs': []}, spending_strategy={'weights': []}, references=[], warnings=[]), llm_calls={})

    return CatalogGraph(components, defaults=fixture('planner_defaults'),
                        budget_agent=SimpleNamespace(evaluate=evaluate))


def one_day_request():
    request = confirmed_trip_request()
    request['trip'].update(duration_days=1, end_date=request['trip']['start_date'])
    request['daily_preferences'] = []
    request['omitted_meals'] = [{'role': role} for role in ('breakfast', 'lunch', 'dinner')]
    request['meta']['field_sources'] = {k: v for k, v in request['meta']['field_sources'].items()
                         if not k.startswith('daily_preferences.')}
    request['preferences']['interests'] = ['nature']
    return request


def route_data(key):
    common = dict(locations=['park-a', 'park-b', 'station'], mode='motorbike')
    data = dict(handoff_id=key, place_ids=['park-a', 'park-b'],
        endpoints=[dict(start_location_id='station', end_location_id='station')],
        travel_time_matrix=dict(**common, unit='minutes', values=[[0, 10, 10], [10, 0, 10], [10, 10, 0]]),
        travel_distance_matrix=dict(**common, unit='m', values=[[0, 200, 300], [200, 0, 400], [300, 400, 0]]),
        travel_cost_per_km=0)
    return data


@pytest.mark.parametrize("isolated", [False, True])
def test_chat_handoff_solve_and_read_accepted_itinerary(isolated):
    import asyncio
    from datetime import date

    from ai.workflows.planning.graph_workflow import GraphRun
    from ai.workflows.planning.service import PlanTripService
    from app.services.planning import planning_input, RouteData
    from orchestrator_support import chat, finish, planning_call, MockLLMAdapter
    from shared.contracts import TripRequest

    planner = graph()
    seed = TripRequest.model_validate(one_day_request())
    composer = MockLLMAdapter([dict(kind='final', output=dict(text='Đã xếp lịch.'))])
    turn = chat(planner, 'Lập lịch', planning_call(), seed=seed, composer=composer)
    assert turn.tool_status == 'HANDOFF_READY', (turn.error, turn.run.errors)
    assert turn.handoff_id and not composer.requests
    restored = GraphRun.model_validate_json(turn.run.model_dump_json())
    payload = route_data(turn.handoff_id)
    if isolated:
        for key in ('travel_time_matrix', 'travel_distance_matrix'):
            payload[key]['values'][0] = [0, None, None]
            for row in payload[key]['values'][1:]:
                row[0] = None
    routes = RouteData.model_validate(payload)
    solved = asyncio.run(PlanTripService(planner).solve(
        restored, planning_input(restored, routes), date(2026, 11, 4)))
    if isolated:
        assert solved.state.status == 'awaiting_relaxation'
        assert solved.planning_failure_code == 'routing_unavailable'
        assert solved.outputs['planning_engine'].diagnostics.native_solver_status == 'INFEASIBLE'
        assert solved.final_result is None
        assert planner.components.place_agent.find.await_count == 1
        return
    assert solved.state.status == 'completed', solved.errors
    assert solved.outputs['validator'].is_valid
    assert solved.state.request_id == turn.run.state.request_id
    read = chat(planner, 'Xem lịch', planning_call(action='read_result'), finish(),
                previous=GraphRun.model_validate_json(solved.model_dump_json()), composer=composer)
    assert read.tool_status == 'COMPLETED'
    assert read.reply == 'Đã xếp lịch.\n\nLưu ý: Chi phí trong lịch trình chưa bao gồm tiền di chuyển.'
    assert len(composer.requests) == 1


@pytest.mark.postgres
def test_handoff_to_solver_and_manual_schedule(database):
    user, trip, request_id = seed(database)
    app = create_app(Settings(_env_file=None))
    app.dependency_overrides[get_current_user_id] = lambda: user
    app.dependency_overrides[get_graph_orchestrator] = graph
    app.dependency_overrides[get_session] = database.session
    path = f'/api/v1/requests/{request_id}'
    trip_path = f'/api/v1/trips/{trip}'
    with TestClient(app) as client:
        request = one_day_request()
        response = client.post(path + '/run', json={'trip_request': request})
        assert response.status_code == 200, response.text[:400]
        run = response.json()
        assert run['state']['status'] == 'planning', run['errors']
        key = run['state']['artifacts']['planning_input_id']
        assert key and run['outputs']['planning_input_builder']['readiness'].startswith('READY')
        data = route_data(key)
        assert client.post(path + '/solve', json=data | {'handoff_id': str(uuid4())}).status_code == 409
        assert client.post(path + '/solve', json=data | {'place_ids': ['park-b']}).status_code == 422
        response = client.post(path + '/solve', json=data)
        assert response.status_code == 200, response.text[:400]
        solved = response.json()
        assert solved['state']['status'] == 'completed', solved['errors']
        assert solved['outputs']['validator']['is_valid']
        assert client.post(path + '/solve', json=data).status_code == 409
        original = client.get(path + '/result').json()
        workspace = client.get(trip_path + '/workspace').json()
        assert workspace['activities']
        assert workspace['revision'] == 1
        assert 'park-a' in client.get(trip_path + '/map').json()['places']
        assert client.patch(trip_path + '/workspace', json={
            'expected_revision': workspace['revision'], 'activities': []}).json()['activities'] == []
        assert client.get(trip_path + '/itinerary').json()['itinerary'] == original
        assert client.patch(trip_path + '/workspace', json={
            'expected_revision': 2, 'reset_activities': True}).json()['activities'] == workspace['activities']
        assert client.delete(trip_path).status_code == 204
        assert client.get(path + '/result').status_code == 404


def test_route_subset_keeps_bound_price_limits_and_evidence():
    from app.services.planning import planning_input, RouteData
    from orchestrator_support import chat, planning_call
    from shared.contracts import TripRequest

    request = one_day_request()
    request['price_limits'] = [dict(id='ticket', place_reference='park-a', service_scope='admission',
        amount=25, currency='VND', unit='VND_PER_PERSON_VISIT', quantifier='all', is_hard=True,
        provenance={'source': 'user', 'evidence': 'Admission up to 25'})]
    turn = chat(graph(), 'Lập lịch', planning_call(), seed=TripRequest.model_validate(request))
    assert turn.tool_status == 'HANDOFF_READY'
    data = route_data(turn.handoff_id)
    data['place_ids'] = ['park-a']
    for name in ('travel_time_matrix', 'travel_distance_matrix'):
        data[name].update(locations=['park-a', 'station'], values=[[0, 10], [10, 0]])
    scenario = planning_input(turn.run, RouteData.model_validate(data))
    assert [item.place_id for item in scenario.candidate_places] == ['park-a']
    limit, = scenario.price_limits
    assert limit.place_id == 'park-a' and limit.amount == 25
    assert scenario.price_snapshots['park-a'].evaluation_artifact_id == turn.run.state.artifacts.costed_candidates_id
    assert scenario.time_constraints.days[0].start_location_id == 'station'
