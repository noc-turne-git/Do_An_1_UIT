"""Intent handoff and graph action decisions use offline components only."""
from unittest.mock import AsyncMock

from ai.orchestration.graph_workflow import GraphRun
from ai.orchestration.request_updates import empty_request
from orchestrator_support import chat, planning_call, change, finish, MockLLMAdapter
from shared.contracts import TripRequest
from test_destination_resolution import request, result
from test_turn_processing import setup_turn


def partial_destination():
    value = TripRequest.model_validate(request('USER_UNKNOWN'))
    data = value.model_dump(mode='json')
    data['trip'].update(start_date=None, end_date=None, duration_days=None)
    data['travelers'].update(adults=None, children=None)
    return TripRequest.model_validate(data)


def test_orchestrator_hands_recommendation_to_graph_without_inventing_selection():
    graph, _, _ = setup_turn()
    parsed = chat(graph, 'Suggest destinations', planning_call(action='destination_recommendation'),
                  seed=empty_request())
    assert parsed.planning is True
    assert parsed.request.destination.selection_intent == 'USER_UNKNOWN'
    assert parsed.request.destination.selection_authority == 'USER'
    assert parsed.request.destination.destination_source is None


def test_orchestrator_keeps_informational_advice_direct():
    graph, _, _ = setup_turn()
    previous = partial_destination()
    composer = MockLLMAdapter([dict(kind='final', output=dict(text='Here is the advice'))])
    parsed = chat(graph, 'What is there to do?', finish('information'), composer=composer, seed=previous)
    assert parsed.reply == 'Here is the advice'
    assert parsed.planning is False
    assert parsed.request == previous


def test_recommendations_without_dates_or_travelers_offer_choice_and_resume():
    graph, _, components = setup_turn()
    components.destination_agent.select = AsyncMock(return_value=result())
    value = partial_destination()
    first = chat(graph, 'Suggest destinations', planning_call(action='destination_recommendation'),
                 seed=value).run
    assert first.state.status == 'clarifying'
    assert first.pending_questions[0].kind == 'destination_choice'
    assert 'constraint_planner' not in first.visits
    restored = GraphRun.model_validate_json(first.model_dump_json())
    assert restored.itinerary_requested is False


def test_choice_resumes_snapshot_without_starting_itinerary():
    graph, _, components = setup_turn()
    components.destination_agent.select = AsyncMock(side_effect=[result(), result('selected')])
    first = chat(graph, 'Suggest destinations', planning_call(action='destination_recommendation'),
                 seed=partial_destination()).run
    restored = GraphRun.model_validate_json(first.model_dump_json())
    chosen = chat(graph, '1', planning_call(action='destination_selection'), finish(), previous=restored).run
    assert chosen.outputs['destination_agent'].selection_method == 'USER_CHOICE'
    assert chosen.outputs['request_parser'].destination.destination_source == 'USER'
    assert chosen.itinerary_requested is False
    assert 'constraint_planner' not in chosen.visits


def test_itinerary_modification_runs_planning_again():
    from test_graph_workflow import workflow
    graph = workflow()
    initial = TripRequest.model_validate(request('EXPLICIT'))
    first = chat(graph, 'Plan the itinerary', planning_call(), finish(), seed=initial).run
    assert first.state.status == 'completed', first.errors
    edited = initial.model_copy(deep=True)
    edited.travelers.adults += 1
    second = chat(graph, 'Add one adult', planning_call(change('travelers.adults', edited.travelers.adults),
        action='itinerary_modification'), finish(), previous=GraphRun.model_validate_json(first.model_dump_json())).run
    assert second.state.status == 'completed', second.errors
    assert second.outputs['request_parser'].travelers.adults == edited.travelers.adults
    assert second.state.artifacts.itinerary_id != first.state.artifacts.itinerary_id
