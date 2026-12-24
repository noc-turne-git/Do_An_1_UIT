"""Intent handoff and graph action decisions use offline components only."""
from unittest.mock import AsyncMock

import pytest

from ai.workflows.planning.graph_workflow import GraphRun
from ai.workflows.request_updates import empty_request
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
    assert parsed.planning_turn is False
    assert parsed.request.destination.selection_intent == 'USER_UNKNOWN'
    assert parsed.request.destination.selection_authority == 'USER'
    assert parsed.request.destination.destination_source is None


def test_orchestrator_keeps_informational_advice_direct():
    graph, _, _ = setup_turn()
    previous = partial_destination()
    composer = MockLLMAdapter([dict(kind='final', output=dict(text='Here is the advice'))])
    parsed = chat(graph, 'What is there to do?', finish('information'), composer=composer, seed=previous)
    assert parsed.reply == 'OK'
    assert composer.requests == []
    assert parsed.planning is False
    assert parsed.request == previous


@pytest.mark.parametrize('recovers', [True, False])
def test_destination_selection_requires_existing_trip_context(recovers):
    graph, _, components = setup_turn()
    components.destination_agent.select = AsyncMock()
    call = planning_call(change('destination.city', 'Nha Trang'), action='destination_selection')
    retry = finish('conversation') if recovers else planning_call(
        change('destination.city', 'Nha Trang'), action='destination_selection', call_id='retry')
    llm = MockLLMAdapter([call, retry])

    turn = chat(graph, 'nha trang', llm=llm)

    assert len(llm.requests) == 2
    assert any(message['role'] == 'tool' and message['output']['error_code'] == 'NO_ACTIVE_DESTINATION_CONTEXT'
               for message in llm.requests[1].messages)
    components.destination_agent.select.assert_not_awaited()
    assert turn.run is None and turn.consultation is None
    assert turn.request.destination.city is None
    assert (turn.error is None) == recovers
    if recovers:
        assert turn.reply == 'OK'


def test_total_only_leaves_age_split_for_itinerary_collection():
    graph, _, components = setup_turn()
    components.destination_agent.select = AsyncMock(side_effect=[result(), result('selected')])
    suggested = chat(graph, 'Suggest destinations for 2 people',
        planning_call(action='destination_recommendation'), seed=empty_request()).run
    option = next(o for o in suggested.pending_questions[0].options if o.option_id == 'dalat')
    first = chat(graph, option.city, planning_call(action='destination_selection',
        selected_option_id=option.option_id), previous=suggested)
    assert first.tool_status == 'DESTINATION_RESOLVED'
    assert first.request.travelers.adults is None
    assert first.request.travelers.children is None
    planned = chat(graph, 'Lên lịch cho 2 người', planning_call(), previous=first.run)
    assert {'travelers.adults', 'travelers.children'} <= set(planned.request.missing_fields)


def test_traveler_summary_is_derived_and_legacy_total_can_be_read():
    from ai.workflows.destination.response import trip_facts
    from ai.workflows.request_updates import apply_changes, RequestPatch, Change

    changes = [Change(path='travelers.adults', value_json='2', decision='SPECIFIED'),
               Change(path='travelers.children', value_json='1', decision='SPECIFIED')]
    party = apply_changes(empty_request(), RequestPatch(changes=changes))
    assert trip_facts(party)['travelers'] == '3 người (2 người lớn, 1 trẻ em)'
    payload = party.model_dump(mode='json')
    payload['travelers']['total'] = 3
    payload['meta']['field_sources']['travelers.total'] = 'user'
    assert TripRequest.model_validate(payload) == party
    with pytest.raises(ValueError, match='Unknown request path'):
        apply_changes(party, RequestPatch(changes=[
            Change(path='travelers.total', value_json='2', decision='SPECIFIED')]))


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
    option = min(restored.pending_questions[0].options, key=lambda item: item.rank)
    choice = chat(graph, 'A đi', planning_call(action='destination_selection',
        selected_option_id=option.option_id), previous=restored)
    chosen = choice.run
    assert chosen.outputs['destination_agent'].selection_method == 'USER_CHOICE'
    assert chosen.outputs['request_parser'].destination.destination_source == 'user'
    assert chosen.itinerary_requested is False
    assert choice.planning_turn is False
    assert 'constraint_planner' not in chosen.visits
    follow_up = chat(graph, 'ok', finish('destination_next_step'), previous=chosen)
    assert 'lên lịch trình' in follow_up.reply and 'điều chỉnh lựa chọn' in follow_up.reply
    assert follow_up.run == chosen and not follow_up.run.pending_questions
    planned = chat(graph, 'Lên lịch trình nhé', planning_call(), previous=chosen)
    assert planned.run.itinerary_requested and planned.run.pending_questions[0].kind == 'trip_request'
    assert planned.planning_turn is True
    assert planned.request.destination.city == option.city


@pytest.mark.parametrize('prior_intent', [True, False])
def test_explicit_itinerary_intent_survives_destination_choice(prior_intent):
    graph, _, components = setup_turn()
    components.destination_agent.select = AsyncMock(side_effect=[result(), result('selected')])
    first = chat(graph, 'Lên lịch đi biển 3 ngày' if prior_intent else 'Gợi ý đi biển 3 ngày',
        planning_call(change('trip.duration_days', 3),
                      action='itinerary_planning' if prior_intent else 'destination_recommendation'),
        seed=partial_destination()).run
    if prior_intent:
        components.destination_agent.select.side_effect = [result(), result('selected')]
        refined = chat(graph, 'Gợi ý chỗ đi thư thả hơn', planning_call(change('preferences.pace', 'relaxed'),
            action='destination_recommendation', destination_action='refine'), previous=first)
        assert not refined.error
        first = refined.run
    option = min(first.pending_questions[0].options, key=lambda item: item.rank)
    selection = chat(graph, 'A đi' if prior_intent else 'A đi, lên lịch giúp mình',
        planning_call(action='destination_selection' if prior_intent else 'itinerary_planning',
                      selected_option_id=option.option_id), previous=first)
    assert selection.tool_status == 'NEEDS_INPUT' and selection.run.itinerary_requested
    assert selection.request.trip.duration_days == 3
    assert selection.run.pending_questions[0].kind == 'trip_request'
    assert selection.run.pending_questions[0].fields == ['travelers.adults', 'travelers.children']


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
