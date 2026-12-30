"""Offline tool, profile and card integration on isolated PostgreSQL."""
import pytest
from sqlalchemy import text
from uuid import uuid4, UUID

from app.db.models import ConversationRecord, PlaceRecord
from app.repositories.conversation_memory import ConversationMemoryRepository
from test_chat_favorites import favorite_chat, send

pytestmark = pytest.mark.postgres


def tool(action, **arguments):
    return {'kind': 'tools', 'tool_calls': [{'name': 'manage_travel_preferences', 'id': str(uuid4()),
                                            'arguments': {'action': action, **arguments}}]}


def test_crud_and_privacy(database, favorite_chat):
    client, _, owners, current, responses, calls = favorite_chat
    responses.append([tool('add', path='foodPreferences.restaurants', value='Local street food',
                           intent='profile', evidence='street food')])
    added = send(client, {'content': 'Remember street food'})
    assert not added['travel_preferences_changed']
    card = added['assistant']['travel_preferences_card']
    assert card['status'] == 'pending' and card['after'] == 'Local street food'
    assert not client.get('/api/v1/profile').json()['preferences'].get('foodPreferences', {}).get('restaurants')
    confirmed = send(client, {'conversation_id': added['conversation_id'], 'content': 'Confirm',
        'expected_revision': card['revision'], 'travel_preference_answer': {'proposal_id': card['card_id'], 'decision': 'confirm'}})
    assert confirmed['travel_preferences_changed'], confirmed
    assert client.get('/api/v1/profile').json()['preferences']['foodPreferences']['restaurants'] == ['Local street food']
    responses.append([tool('update', path='foodPreferences.restaurants', old_value='Local street food',
                           value='Coffee shops', intent='profile', evidence='coffee')])
    updated = send(client, {'conversation_id': added['conversation_id'], 'content': 'Remember coffee instead'})
    card = updated['assistant']['travel_preferences_card']
    assert card['status'] == 'pending', updated
    answer = {'conversation_id': added['conversation_id'], 'content': 'Confirm', 'expected_revision': card['revision'],
              'input_id': str(uuid4()), 'travel_preference_answer': {'proposal_id': card['card_id'], 'decision': 'confirm'}}
    current[0] = owners[1]
    assert client.post('/api/v1/chat/messages', json=answer).status_code == 404
    current[0] = owners[0]
    result = send(client, answer)
    assert result['travel_preferences_changed']
    assert send(client, answer) == result
    assert client.get('/api/v1/profile').json()['preferences']['foodPreferences']['restaurants'] == ['Coffee shops']
    responses.append([tool('list')])
    listed = send(client, {'conversation_id': added['conversation_id'], 'content': 'Travel preferences'})
    card = listed['assistant']['travel_preferences_card']
    item, = card['inventory']['items']
    assert item['value'] == 'Coffee shops'
    prepared = send(client, {'conversation_id': added['conversation_id'], 'content': 'Travel preferences',
        'expected_revision': card['revision'], 'travel_preference_action': {'card_id': card['card_id'],
        'command': {'action': 'delete', 'path': item['path'], 'item_id': item['id'], 'expected_revision': item['revision']}}})
    card = prepared['assistant']['travel_preferences_card']
    deleted = send(client, {'conversation_id': added['conversation_id'], 'content': 'Confirm',
        'expected_revision': card['revision'], 'travel_preference_answer': {'proposal_id': card['card_id'], 'decision': 'confirm'}})
    assert deleted['travel_preferences_changed']
    assert client.get('/api/v1/profile').json()['preferences']['foodPreferences']['restaurants'] == []
    history_url = f"/api/v1/chat/conversations/{added['conversation_id']}/messages"
    history = client.get(history_url).json()
    assert [message['message_id'] for message in history if message['role'] == 'user'] == [
        added['message_id'], updated['message_id'], listed['message_id'],
    ]
    assert listed['content'] == prepared['content'] == 'Travel preferences'
    assert any(message['message_id'] == prepared['assistant']['message_id']
               and message['travel_preferences_card']['card_id'] == card['card_id'] for message in history)
    assert [message['message_id'] for message in client.get(history_url, params={'limit': 2}).json()] == [
        prepared['assistant']['message_id'], deleted['assistant']['message_id'],
    ]
    with database.sessions() as session:
        conversation = session.get(ConversationRecord, UUID(added['conversation_id']))
        assert not ConversationMemoryRepository(session, conversation).load().recent
        assert not session.scalar(text("SELECT has_column_privilege('authenticated', 'profiles', 'preferences', 'UPDATE')"))
    assert not responses


def test_chat_add_with_legacy_food_waits_for_confirmation(favorite_chat):
    client, _, _, _, responses, _ = favorite_chat
    profile = {'foodPreferences': {'restaurants': ['Coffee shops'], 'dietaryRestrictions': ['Vegan']},
               'personalizationMemories': {'Food': ['Dietary restrictions: Vegan']}}
    assert client.patch('/api/v1/profile', json={'preferences_patch': profile}).status_code == 200
    proposal = tool('add', path='foodPreferences.restaurants', value='Local street food',
                    intent='profile', evidence='street food')
    responses.append([proposal])
    pending = send(client, {'content': 'Remember street food'})
    card = pending['assistant']['travel_preferences_card']
    assert card['status'] == 'pending' and card['after'] == 'Local street food'
    assert not pending['travel_preferences_changed']
    assert client.get('/api/v1/profile').json()['preferences']['foodPreferences'] == profile['foodPreferences']
    cancelled = send(client, {'conversation_id': pending['conversation_id'], 'content': 'Cancel',
        'expected_revision': card['revision'], 'travel_preference_answer': {'proposal_id': card['card_id'], 'decision': 'cancel'}})
    assert not cancelled['travel_preferences_changed']
    assert client.get('/api/v1/profile').json()['preferences']['foodPreferences'] == profile['foodPreferences']

    responses.append([proposal])
    pending = send(client, {'conversation_id': pending['conversation_id'], 'content': 'Remember street food'})
    card = pending['assistant']['travel_preferences_card']
    confirmed = send(client, {'conversation_id': pending['conversation_id'], 'content': 'Confirm',
        'expected_revision': card['revision'], 'travel_preference_answer': {'proposal_id': card['card_id'], 'decision': 'confirm'}})
    assert confirmed['travel_preferences_changed']
    stored = client.get('/api/v1/profile').json()
    assert stored['preferences']['personalizationMemories'] == profile['personalizationMemories']
    assert stored['preferences']['foodPreferences'] == {'restaurants': ['Coffee shops', 'Local street food'],
                                                       'dietaryRestrictions': ['Vegan']}
    responses.append([tool('list', group='foodPreferences')])
    listed = send(client, {'content': 'List food preferences'})
    view = listed['assistant']['travel_preferences_card']['inventory']
    assert [item['value'] for item in view['items']] == ['Local street food']
    assert view['legacy_rows'] == profile['personalizationMemories']


def test_chat_edits_and_deletes_legacy_note_with_confirmation(favorite_chat):
    client, _, _, _, responses, _ = favorite_chat
    profile = {'foodPreferences': {'dietaryRestrictions': ['Vegan']},
               'personalizationMemories': {'Food': [None, 'Dietary restrictions: Vegan'], 'Budget': ['Separate note']}}
    assert client.patch('/api/v1/profile', json={'preferences_patch': profile}).status_code == 200
    responses.append([tool('list')])
    listed = send(client, {'content': 'List preferences'})
    conversation = listed['conversation_id']
    responses.append([tool('list', group='foodPreferences')])
    send(client, {'conversation_id': conversation, 'content': 'List food preferences'})

    def propose(result, value):
        card = result['assistant']['travel_preferences_card']
        return send(client, {'conversation_id': conversation, 'content': 'Change note', 'expected_revision': card['revision'],
            'travel_preference_action': {'card_id': card['card_id'], 'legacy_note': {'group': 'Food', 'index': 0, 'value': value}}})

    def answer(result, decision):
        card = result['assistant']['travel_preferences_card']
        return send(client, {'conversation_id': conversation, 'content': decision, 'expected_revision': card['revision'],
            'travel_preference_answer': {'proposal_id': card['card_id'], 'decision': decision}})

    proposed = propose(listed, 'Vegan when traveling')
    card = proposed['assistant']['travel_preferences_card']
    assert card['status'] == 'pending'
    assert card['before'] == 'Dietary restrictions: Vegan' and card['after'] == 'Vegan when traveling'
    assert client.get('/api/v1/profile').json()['preferences']['personalizationMemories'] == profile['personalizationMemories']
    edited = answer(proposed, 'confirm')
    assert edited['travel_preferences_changed']
    updated = client.get('/api/v1/profile').json()['preferences']
    assert updated['personalizationMemories'] == {'Food': [None, 'Vegan when traveling'], 'Budget': ['Separate note']}
    deleted = propose(edited, None)
    assert deleted['assistant']['travel_preferences_card']['after'] is None
    cancelled = answer(deleted, 'cancel')
    assert not cancelled['travel_preferences_changed']
    assert client.get('/api/v1/profile').json()['preferences'] == updated
    assert propose(listed, None)['error_code'] == 'PREFERENCE_CONFLICT'
    deleted = answer(propose(edited, None), 'confirm')
    assert deleted['travel_preferences_changed']
    stored = client.get('/api/v1/profile').json()['preferences']
    assert stored['personalizationMemories'] == {'Food': [None], 'Budget': ['Separate note']}
    assert stored['foodPreferences'] == profile['foodPreferences']
    assert deleted['assistant']['travel_preferences_card']['inventory']['legacy_rows']['Food'] == []


@pytest.mark.parametrize('fault', [False, True])
def test_next_trip_continue_keeps_profile(database, favorite_chat, fault):
    from orchestrator_support import planning_call
    client, _, _, _, responses, _ = favorite_chat
    profile = {'nextTrip': {'hasTrip': True, 'destination': 'Hoi An', 'dateMode': 'flexible', 'flexibleDays': 3,
                            'adults': 2, 'children': 0}}
    assert client.patch('/api/v1/profile', json={'preferences_patch': profile}).status_code == 200
    responses.append([planning_call()])
    offered = send(client, {'content': 'Help me start a trip'})
    card = offered['assistant']['next_trip_offer']
    assert card and card['duration_days'] == 3, offered
    assert offered['trip_request']['destination']['city'] is None
    answer = {'conversation_id': offered['conversation_id'], 'content': 'Continue', 'input_id': str(uuid4()),
        'expected_revision': card['revision'], 'next_trip_answer': {'offer_id': card['offer_id'], 'decision': 'continue'}}
    if fault:
        from app.services.workflow_factory import get_graph_orchestrator
        original = client.app.dependency_overrides[get_graph_orchestrator]
        def interrupted():
            result = original()
            async def fail(*args, **kwargs):
                raise RuntimeError('simulated downstream interruption')
            result.run_turn = fail
            return result
        client.app.dependency_overrides[get_graph_orchestrator] = interrupted
        with pytest.raises(RuntimeError, match='simulated downstream interruption'):
            send(client, answer)
        client.app.dependency_overrides[get_graph_orchestrator] = original
    accepted = send(client, answer)
    assert send(client, answer) == accepted
    assert accepted['assistant']['next_trip_offer']['status'] == 'continued', accepted
    assert accepted['trip_request']['trip']['duration_days'] == 3
    assert accepted['trip_request']['travelers']['adults'] == 2
    assert client.get('/api/v1/profile').json()['preferences']['nextTrip'] == profile['nextTrip']


@pytest.mark.parametrize('fault', [False, True])
def test_suggestion_gate_apply(database, favorite_chat, fault):
    from app.db.models import PlaceRecord
    from app.services.workflow_factory import get_graph_orchestrator
    from orchestrator_support import planning_call, change
    client, _, _, _, responses, _ = favorite_chat
    original = client.app.dependency_overrides[get_graph_orchestrator]
    def graph():
        result = original()
        result.components.place_agent.catalog = object()
        result.stop_after = 'constraint_planner'
        return result
    client.app.dependency_overrides[get_graph_orchestrator] = graph
    with database.sessions.begin() as session:
        session.add(PlaceRecord(place_id=uuid4().hex, name='Local food', area_id='hoi_an', primary_taxonomy='local_food', taxonomy_tags=['local_food'],
            latitude=15.8, longitude=108.3, source='fixture'))
    assert client.patch('/api/v1/profile', json={'preferences_patch': {'foodPreferences': {'restaurants': ['Local street food']}}}).status_code == 200
    responses.append([planning_call(change('destination.city', 'Hoi An'), change('trip.start_date', '2027-12-10'),
        change('trip.end_date', '2027-12-12'), change('travelers.adults', 2), change('travelers.children', 0))])
    offered = send(client, {'content': 'Plan Hoi An in December 2027 for two adults'})
    card = offered['assistant']['trip_preference_suggestion_card']
    assert card, offered
    assert offered['trip_request']['preferences']['interests'] is None
    item, = card['items']
    answer = {'conversation_id': offered['conversation_id'], 'content': 'Apply', 'input_id': str(uuid4()),
        'expected_revision': card['revision'], 'trip_preference_suggestion_answer': {'offer_id': card['offer_id'],
            'decision': 'apply', 'option_ids': [item['option_id']]}}
    if fault:
        def interrupted():
            result = graph()
            async def fail(*args, **kwargs):
                raise RuntimeError('simulated downstream interruption')
            result.run_turn = fail
            return result
        client.app.dependency_overrides[get_graph_orchestrator] = interrupted
        with pytest.raises(RuntimeError, match='simulated downstream interruption'):
            send(client, answer)
        client.app.dependency_overrides[get_graph_orchestrator] = graph
    applied = send(client, answer)
    assert applied['trip_request']['preferences']['interests'] == ['Local street food']
    assert applied['assistant']['trip_preference_suggestion_card']['status'] == 'applied'
    assert send(client, answer) == applied
    assert client.get('/api/v1/profile').json()['preferences']['foodPreferences']['restaurants'] == ['Local street food']


def test_card_next_trip_false_and_stale_profile(database, favorite_chat):
    client, _, _, _, responses, _ = favorite_chat
    responses.append([tool('add', path='nextTrip', value={'hasTrip': False}, intent='profile', evidence='no trip')])
    proposed = send(client, {'content': 'Remember no trip'})
    card = proposed['assistant']['travel_preferences_card']
    assert card['status'] == 'pending' and card['after'] == {'hasTrip': False}
    accepted = send(client, {'conversation_id': proposed['conversation_id'], 'content': 'Confirm',
        'expected_revision': card['revision'], 'travel_preference_answer': {'proposal_id': card['card_id'], 'decision': 'confirm'}})
    assert accepted['travel_preferences_changed']
    responses.append([tool('list', group='nextTrip')])
    listed = send(client, {'conversation_id': proposed['conversation_id'], 'content': 'List my next trip'})
    assert listed['assistant']['travel_preferences_card']['inventory']['items'][0]['value'] == {'hasTrip': False}
    responses.append([tool('update', path='nextTrip', old_value={'hasTrip': False},
        value={'hasTrip': True, 'destination': 'Huế'}, intent='profile', evidence='Huế')])
    updated = send(client, {'conversation_id': proposed['conversation_id'], 'content': 'Remember next trip to Huế'})
    card = updated['assistant']['travel_preferences_card']
    profile = client.get('/api/v1/profile').json()
    assert client.patch('/api/v1/profile', json={'preferences_patch': {'nextTrip': {'hasTrip': True, 'destination': 'Hoi An'}},
        'expected_preferences_revision': profile['travel_preferences']['revision']}).status_code == 200
    result = send(client, {'conversation_id': proposed['conversation_id'], 'content': 'Confirm', 'expected_revision': card['revision'],
        'travel_preference_answer': {'proposal_id': card['card_id'], 'decision': 'confirm'}})
    assert not result['travel_preferences_changed']
    assert result['assistant']['travel_preferences_card']['status'] == 'conflict'
    assert client.get('/api/v1/profile').json()['preferences']['nextTrip']['destination'] == 'Hoi An'


def test_memory_opt_out_blocks_management_and_hides_history(favorite_chat):
    client, _, _, _, responses, _ = favorite_chat
    responses.append([tool('add', path='wrappingUp.notes', value='Private note', intent='profile', evidence='Private note')])
    offered = send(client, {'content': 'Remember Private note'})
    card = offered['assistant']['travel_preferences_card']
    assert client.patch('/api/v1/profile', json={'preferences_patch': {'longTermMemory': False}}).status_code == 200
    result = send(client, {'conversation_id': offered['conversation_id'], 'content': 'Confirm', 'expected_revision': card['revision'],
        'travel_preference_answer': {'proposal_id': card['card_id'], 'decision': 'confirm'}})
    assert result['error_code'] == 'MEMORY_DISABLED'
    assert not result['travel_preferences_changed']
    history = client.get(f"/api/v1/chat/conversations/{offered['conversation_id']}/messages").json()
    assert all(item['travel_preferences_card'] is None for item in history)
    responses.append([tool('list')])
    assert send(client, {'content': 'List my preferences'})['error_code'] == 'MEMORY_DISABLED'


def test_validation_retry_preserves_original_output(favorite_chat):
    client, _, _, _, responses, calls = favorite_chat
    responses.append([tool('add', path='places.visited', value='Huế', intent='profile', evidence='Huế'),
                      tool('add', path='travelStyle.companions', value='Solo', intent='profile', evidence='alone')])
    result = send(client, {'content': 'Remember I travel alone, Huế'})
    assert not result['travel_preferences_changed'] and len(calls) == 2
    assert 'places.visited' in str(calls[1].messages)
    card = result['assistant']['travel_preferences_card']
    assert card['status'] == 'pending'
    confirmed = send(client, {'conversation_id': result['conversation_id'], 'content': 'Confirm',
        'expected_revision': card['revision'], 'travel_preference_answer': {'proposal_id': card['card_id'], 'decision': 'confirm'}})
    assert confirmed['travel_preferences_changed']
    profile = client.get('/api/v1/profile').json()['preferences']
    assert profile['travelStyle']['companions'] == ['Solo'] and 'places' not in profile


def test_suggestion_skip_survives_conversation_deletion(database, favorite_chat):
    from app.db.models import PlaceRecord
    from app.services.workflow_factory import get_graph_orchestrator
    from orchestrator_support import planning_call, change
    client, _, _, _, responses, _ = favorite_chat
    original = client.app.dependency_overrides[get_graph_orchestrator]
    def graph():
        result = original()
        result.components.place_agent.catalog = object()
        result.stop_after = 'constraint_planner'
        return result
    client.app.dependency_overrides[get_graph_orchestrator] = graph
    with database.sessions.begin() as session:
        session.add(PlaceRecord(place_id=uuid4().hex, name='Market', area_id='hoi_an', primary_taxonomy='shopping_market', taxonomy_tags=['shopping_market'],
            latitude=15.8, longitude=108.3, source='fixture'))
    assert client.patch('/api/v1/profile', json={'preferences_patch': {'wrappingUp': {'activities': ['Shopping']}}}).status_code == 200
    def plan():
        return planning_call(change('destination.city', 'Hoi An'), change('trip.start_date', '2027-12-10'),
            change('trip.end_date', '2027-12-12'), change('travelers.adults', 2), change('travelers.children', 0))
    responses.append([plan()])
    offered = send(client, {'content': 'Plan Hoi An'})
    card = offered['assistant']['trip_preference_suggestion_card']
    assert card
    skipped = send(client, {'conversation_id': offered['conversation_id'], 'content': 'Skip',
        'expected_revision': card['revision'], 'trip_preference_suggestion_answer': {'offer_id': card['offer_id'],
            'decision': 'skip', 'option_ids': []}})
    assert skipped['assistant']['trip_preference_suggestion_card']['status'] == 'skipped'
    second = client.post('/api/v1/chat/conversations', json={'trip_id': offered['trip_id'], 'title': 'Other chat'}).json()
    assert client.delete('/api/v1/chat/conversations/' + offered['conversation_id']).status_code == 204
    responses.append([plan()])
    result = send(client, {'conversation_id': second['conversation_id'], 'content': 'Plan Hoi An'})
    assert not result['assistant']['trip_preference_suggestion_card']
    assert result['trip_request']['preferences']['interests'] is None
    with database.sessions() as session:
        assert not session.scalar(text("SELECT has_column_privilege('authenticated', 'trips', 'preference_ledger', 'UPDATE')"))
        assert not session.scalar(text("SELECT has_column_privilege('authenticated', 'trips', 'preference_ledger', 'INSERT')"))


def test_profile_concurrent_sibling_writes_and_same_item_conflict(database, favorite_chat):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from app.repositories.profile_preferences import ProfilePreferences
    from app.services.travel_preferences import inventory, mutate, PreferenceConflict
    client, _, owners, _, _, _ = favorite_chat
    initial = client.patch('/api/v1/profile', json={'preferences_patch': {'foodPreferences': {'restaurants': ['Local street food', 'Coffee shops']}}}).json()
    items = initial['travel_preferences']['items']
    gate = Barrier(2)
    def write(item, value):
        gate.wait()
        with database.sessions.begin() as session:
            row = ProfilePreferences(session, owners[0]).get(lock=True)
            try:
                row.preferences, _ = mutate(row.preferences, action='update', path=item['path'], value=value,
                    item_id=item['id'], expected_revision=item['revision'])
            except PreferenceConflict:
                return 'conflict'
            return 'applied'
    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(write, item, value) for item, value in zip(items, ['Bakeries', 'Food trucks'])]
        assert {future.result(timeout=10) for future in futures} == {'applied'}
    assert set(client.get('/api/v1/profile').json()['preferences']['foodPreferences']['restaurants']) == {'Bakeries', 'Food trucks'}
    with database.sessions() as session:
        current = inventory(ProfilePreferences(session, owners[0]).get().preferences)['items'][0]
    gate = Barrier(2)
    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(write, current, value) for value in ['Coffee shops', 'Cafes/bistros']]
        assert {future.result(timeout=10) for future in futures} == {'applied', 'conflict'}


def test_management_confirmation_rolls_back_on_failure(favorite_chat, monkeypatch):
    from app.services.chat_travel_preferences import ChatTravelPreferences
    client, _, _, _, responses, _ = favorite_chat
    responses.append([tool('add', path='wrappingUp.notes', value='Note', intent='profile', evidence='Note')])
    offered = send(client, {'content': 'Remember Note'})
    card = offered['assistant']['travel_preferences_card']
    answer = {'conversation_id': offered['conversation_id'], 'content': 'Confirm', 'input_id': str(uuid4()),
        'expected_revision': card['revision'], 'travel_preference_answer': {'proposal_id': card['card_id'], 'decision': 'confirm'}}
    original = ChatTravelPreferences.commit
    def interrupted(self, card):
        original(self, card)
        self.session.flush()
        raise RuntimeError('simulated failure before receipt')
    with monkeypatch.context() as patch:
        patch.setattr(ChatTravelPreferences, 'commit', interrupted)
        with pytest.raises(RuntimeError, match='simulated failure before receipt'):
            send(client, answer)
    assert 'wrappingUp' not in client.get('/api/v1/profile').json()['preferences']
    committed = send(client, answer)
    assert committed['travel_preferences_changed']
    assert send(client, answer) == committed
    assert client.get('/api/v1/profile').json()['preferences']['wrappingUp']['notes'] == 'Note'


@pytest.mark.parametrize('case', ['continue', 'decline', 'stale'])
def test_next_trip_multiple_destinations_catalog_consultation(favorite_chat, case):
    from ai.agents.destination.agent import CatalogDestinationAgent, AreaRanking
    from app.services.workflow_factory import get_graph_orchestrator
    from unittest.mock import AsyncMock
    from types import SimpleNamespace
    client, _, _, _, responses, _ = favorite_chat
    original = client.app.dependency_overrides[get_graph_orchestrator]
    def graph():
        result = original()
        catalog = SimpleNamespace(list_areas=AsyncMock(return_value=['hoi_an', 'hue', 'da_lat']))
        agent = CatalogDestinationAgent(client.app.state.settings, catalog)
        async def rank(request, eligible, traveler_messages):
            return AreaRanking(ranked_areas=[{'area_id': area, 'reason': 'Eligible fixture area'} for area in sorted(eligible)]).candidates(eligible)
        agent._rank = rank
        result.components.destination_agent = agent
        return result
    client.app.dependency_overrides[get_graph_orchestrator] = graph
    next_trip = {'hasTrip': True, 'destinations': ['Hoi An', 'Hue'], 'destination': 'Hoi An, Hue', 'adults': 2, 'children': 1}
    assert client.patch('/api/v1/profile', json={'preferences_patch': {'nextTrip': next_trip}}).status_code == 200
    responses.append([{'kind': 'tools', 'tool_calls': [{'name': 'recommend_destination', 'id': 'destination',
        'arguments': {'changes': [], 'ranked_areas': [{'area_id': 'da_lat', 'reason': 'Eligible fixture area'}], 'destination_action': 'none'}}]}])
    offered = send(client, {'content': 'Suggest a destination for my new trip'})
    card = offered['assistant']['next_trip_offer']
    assert card and card['destinations'] == ['Hoi An', 'Hue']
    if case == 'stale':
        profile = client.get('/api/v1/profile').json()
        next_trip = {'hasTrip': False}
        assert client.patch('/api/v1/profile', json={'preferences_patch': {'nextTrip': next_trip},
            'expected_preferences_revision': profile['travel_preferences']['revision']}).status_code == 200
    response = send(client, {'conversation_id': offered['conversation_id'], 'content': case,
        'expected_revision': card['revision'], 'next_trip_answer': {'offer_id': card['offer_id'],
            'decision': 'decline' if case == 'decline' else 'continue'}})
    assert response['assistant']['next_trip_offer']['status'] == {'continue': 'continued', 'decline': 'declined', 'stale': 'stale'}[case]
    assert response['workflow_id'] is None
    options = response['questions'][0]['options']
    assert {option['candidate_id'] for option in options} == ({'hoi_an', 'hue'} if case == 'continue' else {'da_lat'})
    assert response['trip_request']['destination']['city'] is None
    assert client.get('/api/v1/profile').json()['preferences']['nextTrip'] == next_trip


def test_authenticated_role_cannot_write_managed_columns(database, favorite_chat):
    from sqlalchemy.exc import DBAPIError
    client, _, owners, _, _, _ = favorite_chat
    assert client.patch('/api/v1/profile', json={'preferences_patch': {'wrappingUp': {'activities': ['Shopping']}}}).status_code == 200
    with database.engine.begin() as connection:
        connection.execute(text('SET LOCAL ROLE authenticated'))
        connection.execute(text("SELECT set_config('request.jwt.claim.sub', :id, true)"), {'id': str(owners[0])})
        assert connection.scalar(text('SELECT count(*) FROM profiles WHERE id=:id'), {'id': owners[1]}) == 0
        with pytest.raises(DBAPIError):
            with connection.begin_nested():
                connection.execute(text("UPDATE profiles SET preferences='{}'::jsonb WHERE id=:id"), {'id': owners[0]})
        assert connection.scalar(text('SELECT count(*) FROM profiles WHERE id=:id'), {'id': owners[0]}) == 1


def test_lodging_mapping_reaches_real_catalog_with_fake_embedding(database, favorite_chat, monkeypatch):
    import asyncio
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from datetime import date
    from ai.agents.recommendation.agent import GoogleRecommendationAgent
    from ai.workflows.planning.travel_preference_suggestions import apply_suggestions
    from app.repositories.place_catalog import PlaceCatalog
    from app.services.chat_preference_suggestions import ChatPreferenceSuggestions
    from shared.contracts import TripRequest
    from support import confirmed_trip_request
    client, _, owners, _, _, _ = favorite_chat
    settings = client.app.state.settings
    vector = [1.0] + [0.0] * 1023
    pid = uuid4().hex
    with database.sessions.begin() as session:
        session.add(PlaceRecord(place_id=pid, name='Resorts fixture', area_id='hoi_an', category='hotel',
            primary_taxonomy='hotel', taxonomy_tags=['hotel'], types=['resort_hotel'], business_status='OPERATIONAL',
            latitude=15.8, longitude=108.3, source='fixture'))
        session.flush()
        session.execute(text('UPDATE places SET embedding = CAST(:vector AS vector), embedding_model=:model WHERE place_id=:id'),
            {'vector': str(vector), 'model': settings.place_embedding_model, 'id': pid})
    data = confirmed_trip_request()
    data['destination'].update(city='Hoi An', province=None)
    data['trip'].update(lodging_required=True, lodging_nights=1, lodging_preferences=None)
    request = TripRequest.model_validate(data)
    agent = GoogleRecommendationAgent(settings, catalog=PlaceCatalog(database.engine))
    with database.sessions() as session:
        adapter = ChatPreferenceSuggestions(session, owners[0], SimpleNamespace(), enabled=True, place_agent=agent)
        offered = adapter.candidates(request, {'accommodation': {'styles': ['Resorts']}}, {})
        assert [item.mapping for item in offered] == ['Resorts']
        applied = apply_suggestions(request, offered, current_date=date(2026, 11, 4))
        assert applied.trip.lodging_preferences == 'Resorts'
    @asynccontextmanager
    async def embedding_client(_):
        yield object()
    async def embed_texts(client, settings, texts):
        assert texts == ['Resorts']
        return [vector]
    monkeypatch.setattr('ai.agents.recommendation.agent.embedding_client', embedding_client)
    monkeypatch.setattr('ai.agents.recommendation.agent.embed_texts', embed_texts)
    offers = asyncio.run(agent._hotel_rows('Hoi An', applied, [None, None], set(), semantic=True))
    assert pid in {offer.place_id for offer in offers}


def test_overlay_review_via_management_card(favorite_chat):
    client, _, _, _, responses, _ = favorite_chat
    profile = {'foodPreferences': {'restaurants': ['Local street food']}, 'personalizationMemories': {'Food': ['Old custom note']},
               'places': {'visited': ['Huế']}}
    assert client.patch('/api/v1/profile', json={'preferences_patch': profile}).status_code == 200
    responses.append([tool('list', group='foodPreferences')])
    listed = send(client, {'content': 'List my food preferences'})
    card = listed['assistant']['travel_preferences_card']
    assert not card['inventory']['items']
    assert card['inventory']['legacy_rows']['Food'] == ['Old custom note']
    proposed = send(client, {'conversation_id': listed['conversation_id'], 'content': 'Review legacy food',
        'expected_revision': card['revision'], 'travel_preference_action': {'card_id': card['card_id'],
            'legacy_resolution': {'group': 'Food', 'selected': {'foodPreferences.restaurants': ['Coffee shops']}}}})
    card = proposed['assistant']['travel_preferences_card']
    assert card['status'] == 'pending'
    assert client.get('/api/v1/profile').json()['preferences']['personalizationMemories']['Food'] == ['Old custom note']
    confirmed = send(client, {'conversation_id': listed['conversation_id'], 'content': 'Confirm',
        'expected_revision': card['revision'], 'travel_preference_answer': {'proposal_id': card['card_id'], 'decision': 'confirm'}})
    assert confirmed['travel_preferences_changed']
    stored = client.get('/api/v1/profile').json()['preferences']
    assert stored['foodPreferences']['restaurants'] == ['Coffee shops']
    assert 'Food' not in stored['personalizationMemories'] and stored['places'] == profile['places']


def test_management_keeps_pending_planning_question(favorite_chat):
    from orchestrator_support import planning_call, change
    client, _, _, _, responses, _ = favorite_chat
    responses.append([planning_call(change('destination.city', 'Hoi An'))])
    waiting = send(client, {'content': 'Plan Hoi An'})
    question = waiting['questions'][0]
    responses.append([tool('add', path='foodPreferences.restaurants', value='Coffee shops', intent='profile', evidence='Coffee shops')])
    changed = send(client, {'conversation_id': waiting['conversation_id'], 'content': 'Remember Coffee shops as a long-term preference',
        'workflow_id': waiting['workflow_id'], 'episode_id': waiting['episode_id'], 'question_id': question['question_id'],
        'expected_revision': waiting['revision'], 'expected_transitions': waiting['transitions']})
    assert not changed['travel_preferences_changed']
    assert changed['questions'] == waiting['questions']
    assert changed['trip_request'] == waiting['trip_request']
    assert changed['transitions'] == waiting['transitions']
    card = changed['assistant']['travel_preferences_card']
    assert card['status'] == 'pending'
    confirmed = send(client, {'conversation_id': waiting['conversation_id'], 'content': 'Confirm',
        'expected_revision': card['revision'], 'travel_preference_answer': {'proposal_id': card['card_id'], 'decision': 'confirm'}})
    assert confirmed['travel_preferences_changed']
    assert confirmed['questions'] == waiting['questions']
    assert confirmed['trip_request'] == waiting['trip_request']
    assert confirmed['transitions'] == waiting['transitions']


def test_two_conversations_cannot_issue_two_active_trip_offers(database, favorite_chat):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from types import SimpleNamespace
    from app.db.models import TripRecord
    from app.services.chat_preference_suggestions import ChatPreferenceSuggestions
    from shared.contracts import TripRequest
    from support import confirmed_trip_request
    client, _, owners, _, _, _ = favorite_chat
    owner = owners[0]
    assert client.patch('/api/v1/profile', json={'preferences_patch': {'wrappingUp': {'activities': ['Shopping']}}}).status_code == 200
    trip_id = uuid4()
    chats = [uuid4(), uuid4()]
    with database.sessions.begin() as session:
        session.add(TripRecord(trip_id=trip_id, user_id=owner))
        session.flush()
        session.add_all([ConversationRecord(conversation_id=identifier, user_id=owner, trip_id=trip_id, revision=1) for identifier in chats])
        session.add(PlaceRecord(place_id=uuid4().hex, name='Market', area_id='hoi_an', primary_taxonomy='shopping_market', taxonomy_tags=['shopping_market'], latitude=15.8, longitude=108.3, source='fixture'))
    data = confirmed_trip_request()
    data['destination'].update(city='Hoi An', province=None)
    data['preferences'].update(interests=None, taxonomy_interests=[])
    data['meta']['field_sources'].pop('preferences.interests', None)
    data['meta']['field_decisions'].pop('preferences.interests', None)
    data['additional_constraints'] = []
    request = TripRequest.model_validate(data)
    gate = Barrier(2)
    def offer(identifier):
        with database.sessions.begin() as session:
            conversation = session.get(ConversationRecord, identifier)
            adapter = ChatPreferenceSuggestions(session, owner, conversation, enabled=True, place_agent=SimpleNamespace(catalog=object()))
            run = SimpleNamespace(state=SimpleNamespace(trip_id=trip_id, request_id=uuid4(), destination_episode=SimpleNamespace(episode_id=uuid4())))
            gate.wait()
            return adapter.offer(run, request)
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(offer, chats))
    assert sum(result is not None for result in results) == 1
