from datetime import datetime, timedelta, timezone
from copy import deepcopy
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from ai.agents.llm import MockLLMAdapter
from ai.agents.destination.agent import ExplicitDestinationAgent
from ai.interface import build_orchestrator, run_turn
from app.api.auth import get_current_user_id
from app.core.config import Settings
from app.db.models import ConversationRecord, ConversationTurnRecord, PlaceRecord, ProfileRecord, SavedPlaceRecord
from app.db.session import get_session
from app.main import create_app
from app.repositories.conversation_memory import ConversationMemoryRepository
from app.services.catalog_place_reader import CatalogPlaceReader, get_catalog_place_reader
from app.services.chat_favorites import PROPOSAL, ChatFavorites
from app.services.workflow_factory import get_graph_orchestrator
from orchestrator_support import change, planning_call

pytestmark = pytest.mark.postgres


@pytest.fixture
def favorite_chat(database, monkeypatch):
    owners = [uuid4(), uuid4()]
    current = [owners[0]]
    place = uuid4().hex
    with database.sessions() as session:
        session.execute(text('INSERT INTO auth.users(id) VALUES (:id)'), [{'id': user} for user in owners])
        session.add(PlaceRecord(place_id=place, name='Cafe ' + place, area_id='hoi_an', category='cafe'))
        session.commit()
    app = create_app(Settings(_env_file=None, llm_provider='mock', chat_long_term_memory_enabled=True))
    def graph():
        result = build_orchestrator(app.state.settings)
        result.components.destination_agent = ExplicitDestinationAgent()
        return result

    app.dependency_overrides.update({
        get_session: database.session, get_current_user_id: lambda: current[0],
        get_graph_orchestrator: graph,
        get_catalog_place_reader: lambda: CatalogPlaceReader(database.engine),
    })
    responses = []
    calls = []

    async def scripted(*args, **kwargs):
        assert responses, 'Favorite confirmation must not enter the LLM'
        provider = MockLLMAdapter(responses.pop(0))
        try:
            return await run_turn(*args, **kwargs, llm=provider, composer_llm=MockLLMAdapter([]),
                                  summarizer_llm=MockLLMAdapter([]))
        finally:
            calls.extend(provider.requests)

    monkeypatch.setattr('app.api.chat.run_turn', scripted)
    with TestClient(app) as client:
        yield client, place, owners, current, responses, calls


def tool(action, *, call_id='favorite', **arguments):
    return {'kind': 'tools', 'tool_calls': [
        {'name': 'manage_favorite_places', 'id': call_id, 'arguments': dict(action=action, **arguments)}]}


def send(client, payload):
    response = client.post('/api/v1/chat/messages', json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def propose(env, action, *, chat=None, **arguments):
    client, place, _, _, responses, _ = env
    responses.append([tool(action, target={'place_id': place}, **arguments)])
    return send(client, {'conversation_id': chat, 'content': 'Favorite request'})


def answer_payload(proposal, decision='confirm'):
    card = proposal['assistant']['favorite_card']
    assert card['status'] == 'pending'
    return {'conversation_id': proposal['conversation_id'], 'content': decision, 'input_id': str(uuid4()),
            'expected_revision': card['revision'],
            'favorite_answer': {'confirmation_id': card['confirmation_id'], 'decision': decision}}


def test_favorite_cards_crud_history_privacy_and_replay(database, favorite_chat):
    client, place, owners, current, responses, calls = favorite_chat
    responses.append([tool('add', target={'name': 'Cafe ' + place}, note='Ghi chú riêng')])
    proposal = send(client, {'content': 'Save the cafe'})
    assert proposal['tool_status'] == 'NEEDS_CONFIRMATION'
    assert client.get('/api/v1/saved-places').json() == []
    request = answer_payload(proposal)
    assert client.post('/api/v1/chat/messages', json={**request, 'destination_option_id': 'planning'}).status_code == 422
    current[0] = owners[1]
    assert client.post('/api/v1/chat/messages', json=request).status_code == 404
    assert client.get('/api/v1/saved-places').json() == []
    current[0] = owners[0]
    saved = send(client, request)
    assert saved['saved_places_changed'] and saved['assistant']['favorite_card']['status'] == 'confirmed'
    assert send(client, request) == saved
    assert not send(client, {**request, 'input_id': str(uuid4())})['saved_places_changed']
    row, = client.get('/api/v1/saved-places').json()
    assert row['note'] == 'Ghi chú riêng'
    responses.append([tool('list')])
    inspected = send(client, {'content': 'List saved places'})
    assert inspected['conversation_id'] != request['conversation_id']
    assert 'Ghi chú riêng' in inspected['assistant']['content']
    update = propose(favorite_chat, 'update', chat=inspected['conversation_id'], note=None)
    assert update['assistant']['favorite_card']['current_note'] == 'Ghi chú riêng'
    assert 'Ghi chú riêng' not in str(calls[-1].messages)
    assert send(client, answer_payload(update))['saved_places_changed']
    assert client.get('/api/v1/saved-places').json()[0]['note'] is None
    remove = propose(favorite_chat, 'delete', chat=inspected['conversation_id'])
    assert send(client, answer_payload(remove))['saved_places_changed']
    assert client.get('/api/v1/places/' + place).status_code == 200
    history = client.get(f"/api/v1/chat/conversations/{inspected['conversation_id']}/messages").json()
    assert any(item['favorite_card'] and item['favorite_card']['status'] == 'confirmed' for item in history)
    with database.sessions() as session:
        conversation = session.get(ConversationRecord, UUID(inspected['conversation_id']))
        assert not ConversationMemoryRepository(session, conversation).load().recent
    assert not responses


@pytest.mark.parametrize('case,expected', [
    ('cancel', 'cancelled'), ('expire', 'expired'), ('stale', 'conflict'),
    ('deleted', 'conflict'), ('recreated', 'conflict'), ('profile_off', 'conflict'), ('other_write', 'conflict'),
])
def test_unapplied_confirmations(database, favorite_chat, case, expected):
    client, place, owners, _, responses, _ = favorite_chat
    assert client.put('/api/v1/saved-places/' + place).status_code == 204
    projection = propose(favorite_chat, 'update', note='New value')
    request = answer_payload(projection, 'cancel' if case == 'cancel' else 'confirm')
    if case == 'expire':
        with database.sessions() as session:
            receipt = session.get(ConversationTurnRecord, UUID(projection['input_id']))
            payload = deepcopy(receipt.response_payload)
            payload[PROPOSAL]['card']['expires_at'] = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
            receipt.response_payload = payload
            session.commit()
    elif case == 'stale':
        responses.append([{'kind': 'final', 'output': {'kind': 'conversation', 'reply': 'Xin chào'}}])
        send(client, {'conversation_id': projection['conversation_id'], 'content': 'Greeting'})
    elif case in {'deleted', 'recreated'}:
        assert client.delete('/api/v1/saved-places/' + place).status_code == 204
        if case == 'recreated':
            assert client.put('/api/v1/saved-places/' + place).status_code == 204
    elif case == 'profile_off':
        assert client.patch('/api/v1/profile', json={'preferences_patch': {'longTermMemory': False}}).status_code == 200
        assert client.patch('/api/v1/profile', json={'preferences_patch': {'personality': 'casual'}}).status_code == 200
        assert client.get('/api/v1/profile').json()['preferences']['longTermMemory'] is False
    elif case == 'other_write':
        item, = client.get('/api/v1/saved-places').json()
        assert client.patch('/api/v1/saved-places/' + place,
                            json={'note': 'Web edit', 'expected_revision': item['revision']}).status_code == 200
        assert client.patch('/api/v1/saved-places/' + place,
                            json={'note': 'Stale edit', 'expected_revision': item['revision']}).status_code == 409
    result = send(client, request)
    assert result['assistant']['favorite_card']['status'] == expected
    assert not result['saved_places_changed']
    with database.sessions() as session:
        row = session.get(SavedPlaceRecord, (owners[0], place))
        assert (row.note if row else None) == ('Web edit' if case == 'other_write' else None)


def test_favorite_candidate_lookup_stays_scoped_with_hundreds_of_places(database, favorite_chat):
    _, place, owners, _, _, _ = favorite_chat
    others = [f'{place}-{i}' for i in range(300)]
    with database.sessions() as session:
        session.add_all(PlaceRecord(place_id=p, name=p, area_id='hoi_an') for p in others)
        session.flush()
        session.add_all([*(SavedPlaceRecord(user_id=owners[0], place_id=p) for p in others),
                         SavedPlaceRecord(user_id=owners[1], place_id=place)])
        session.flush()
        eligible = [place, *others[:20]]
        assert ChatFavorites(session, owners[0], None, enabled=True).matching_ids(eligible) == set(others[:20])
        assert ChatFavorites(session, owners[1], None, enabled=True).matching_ids(eligible) == {place}
        session.get(ProfileRecord, owners[0]).preferences = {'longTermMemory': False}
        session.flush()
        assert not ChatFavorites(session, owners[0], None, enabled=True).matching_ids(eligible)


def test_notes_migration_backfills_existing_saved_places(database):
    with database.sessions() as session:
        saved = session.get(SavedPlaceRecord, (database.pre_upgrade_user_id, database.pre_favorites_place_id))
        assert saved.note is None and isinstance(saved.revision, UUID)
        assert saved.saved_at == saved.updated_at == datetime(2026, 1, 1, tzinfo=timezone.utc)


def test_confirmation_commit_failure_rolls_back_and_retries(favorite_chat, monkeypatch):
    client, _, _, _, _, _ = favorite_chat
    payload = answer_payload(propose(favorite_chat, 'add', note='Save once'))
    commit = Session.commit

    def fail_commit(self):
        raise RuntimeError('Test failure before commit')

    with monkeypatch.context() as patch:
        patch.setattr(Session, 'commit', fail_commit)
        with pytest.raises(RuntimeError, match='before commit'):
            send(client, payload)
    assert Session.commit is commit
    assert client.get('/api/v1/saved-places').json() == []
    assert send(client, payload)['saved_places_changed']
    assert client.get('/api/v1/saved-places').json()[0]['note'] == 'Save once'


def test_conversation_card_revisions_conflict_across_two_conversations(favorite_chat):
    client, place, _, _, _, _ = favorite_chat
    assert client.put('/api/v1/saved-places/' + place).status_code == 204
    first = propose(favorite_chat, 'update', note='First')
    second = propose(favorite_chat, 'update', note='Second')
    assert send(client, answer_payload(first))['saved_places_changed']
    rejected = send(client, answer_payload(second))
    assert rejected['assistant']['favorite_card']['status'] == 'conflict'
    assert client.get('/api/v1/saved-places').json()[0]['note'] == 'First'


def test_favorite_read_retries_invalid_reference_and_paginates(favorite_chat):
    client, place, _, _, responses, calls = favorite_chat
    assert client.put('/api/v1/saved-places/' + place).status_code == 204
    responses.append([
        tool('delete', target={'reference_id': 'not-issued'}),
        tool('list', call_id='retry', limit=1),
    ])
    result = send(client, {'content': 'List my saved places'})
    assert result['tool_status'] == 'LISTED'
    assert len(calls) == 2
    assert calls[-1].messages[-1]['output']['validation_error']['valid_reference_ids'] == []
    assert not result['saved_places_changed']


def test_favorite_card_preserves_open_planning_question(favorite_chat):
    client, place, _, _, responses, _ = favorite_chat
    responses.append([planning_call(change('destination.city', 'Nha Trang'),
                                    change('trip.duration_days', 2), change('travelers.children', 0))])
    pending = send(client, {'content': 'Lập lịch đi Nha Trang 2 ngày, không có trẻ em.'})
    assert pending['tool_status'] == 'NEEDS_INPUT', pending
    question, = pending['questions']
    responses.append([tool('add', target={'place_id': place})])
    proposal = send(client, {
        'conversation_id': pending['conversation_id'], 'content': 'Save this cafe',
        'expected_revision': pending['revision'], 'expected_transitions': pending['transitions'],
        'expected_input_revision': pending['input_revision'], 'workflow_id': pending['workflow_id'],
        'episode_id': pending['episode_id'], 'question_id': question['question_id'],
    })
    assert proposal['questions'] == pending['questions']
    result = send(client, answer_payload(proposal))
    assert result['saved_places_changed']
    assert result['questions'] == pending['questions']
    assert result['transitions'] == pending['transitions']


def test_list_next_page_projects_only_bound_filter(database, favorite_chat):
    client, place, owners, _, responses, calls = favorite_chat
    with database.sessions() as session:
        extra = PlaceRecord(place_id=place + '-2', name='Another Cafe', category='cafe', area_id='hoi_an')
        session.add(extra)
        session.flush()
        session.add_all([SavedPlaceRecord(place_id=pid, user_id=owners[0], note='Private note')
                         for pid in (place, extra.place_id)])
        session.commit()
    filter_ = {'area_id': 'hoi_an'}
    responses.append([tool('list', limit=1, filter=filter_)])
    first = send(client, {'content': 'List saved places in Hoi An'})
    assert first['tool_status'] == 'LISTED' and 'xem tiếp' in first['assistant']['content']
    responses.append([tool('list', limit=1, offset=1, filter=filter_)])
    second = send(client, {'conversation_id': first['conversation_id'], 'content': 'Xem tiếp'})
    assert 'xem tiếp' not in second['assistant']['content']
    context = calls[-1].messages[1]['content']
    assert context['favorite_next_page'] == {'action': 'list', 'filter': filter_, 'limit': 1, 'offset': 1}
    assert 'Private note' not in str(context)


def test_saved_name_lookup_filters_owner_before_ambiguity_and_revalidates_choice(database, favorite_chat):
    client, place, owners, _, responses, calls = favorite_chat
    name = 'Cafe ' + place
    with database.sessions() as session:
        duplicates = [f'{place}-dup{i}' for i in range(8)]
        session.add_all(PlaceRecord(place_id=pid, name=name, area_id='hoi_an') for pid in duplicates)
        session.flush()
        session.add_all([SavedPlaceRecord(place_id=duplicates[-1], user_id=owners[0]),
                         SavedPlaceRecord(place_id=duplicates[-2], user_id=owners[0]),
                         SavedPlaceRecord(place_id=place, user_id=owners[1])])
        session.commit()
    responses.append([tool('delete', target={'name': name, 'area_id': 'hoi_an'})])
    first = send(client, {'content': 'Remove the cafe from favorites'})
    assert first['tool_status'] == 'NEEDS_INPUT'
    with database.sessions() as session:
        receipt = session.get(ConversationTurnRecord, UUID(first['input_id']))
        choices = {item['place_id']: item['reference_id'] for item in receipt.response_payload['_favorite_choices']}
    assert set(choices) == set(duplicates[-2:])
    assert client.delete('/api/v1/saved-places/' + duplicates[-1]).status_code == 204
    responses.append([tool('delete', target={'reference_id': choices[duplicates[-2]]})])
    second = send(client, {'conversation_id': first['conversation_id'], 'content': 'Remove the other cafe'})
    projected = calls[-1].messages[1]['content']['favorite_places']['items']
    assert [item['place_id'] for item in projected] == [duplicates[-2]]
    assert send(client, answer_payload(second))['saved_places_changed']


def test_guest_tool_unavailable_and_cannot_answer_account_card(favorite_chat):
    client, _, _, _, responses, calls = favorite_chat
    proposal = propose(favorite_chat, 'add')
    guest = client.post('/api/v1/chat/anonymous-sessions').json()['anonymous_session_id']
    headers = {'X-Anonymous-Session-ID': guest}
    assert client.post('/api/v1/chat/messages', json=answer_payload(proposal), headers=headers).status_code == 404
    responses.append([{'kind': 'final', 'output': {'kind': 'conversation', 'reply': 'Xin chào'}}])
    result = client.post('/api/v1/chat/messages', json={'content': 'Xin chào'}, headers=headers)
    assert result.status_code == 201
    assert all(tool['name'] != 'manage_favorite_places' for tool in calls[-1].tools)
