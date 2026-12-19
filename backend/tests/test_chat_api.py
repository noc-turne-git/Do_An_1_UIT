from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch
from uuid import uuid4

from fastapi.testclient import TestClient
from app.api.auth import get_current_user_id
from app.core.config import Settings
from app.db.models import AnonymousSessionRecord, MessageRecord, TripRecord, ConversationRecord
from app.db.session import get_session
from app.main import create_app
from app.services.workflow_factory import get_graph_orchestrator
from shared.contracts import TripRequest
from ai.orchestration.mock_workflow import fixture
from ai.orchestration.request_updates import empty_request
from ai.orchestration.turns import TurnResult
from app.db.models import WorkflowRequestRecord, WorkflowArtifactRecord


def setup_client(settings=None):
    app = create_app(settings or Settings(_env_file=None))
    session = MagicMock()
    session.bind = None
    session.get.return_value = None
    user = uuid4()
    app.dependency_overrides[get_current_user_id] = lambda: user
    app.dependency_overrides[get_session] = lambda: session
    app.dependency_overrides[get_graph_orchestrator] = lambda: MagicMock()
    def fill_defaults():
        for call in session.add.call_args_list:
            row = call.args[0]
            if isinstance(row, MessageRecord):
                row.created_at = datetime.now(timezone.utc)
    session.flush.side_effect = fill_defaults
    return app, session, user


def test_send_creates_conversation_without_trip_and_stores_unicode_message(caplog):
    app, session, user = setup_client()
    turn = TurnResult(empty_request(), 'Mình có thể giúp gì?', planning=False)
    with patch('app.api.chat.run_turn', return_value=turn), TestClient(app) as client, caplog.at_level('INFO'):
        response = client.post('/api/v1/chat/messages', json={'content': '  Đi Đà Lạt 3 ngày  '})
    assert response.status_code == 201, response.text
    data = response.json()
    rows = [call.args[0] for call in session.add.call_args_list]
    assert isinstance(rows[0], ConversationRecord) and rows[0].user_id == user
    assert rows[1].conversation_id == rows[0].conversation_id
    assert not any(isinstance(row, TripRecord) for row in rows)
    assert data['content'] == 'Đi Đà Lạt 3 ngày' and data['role'] == 'user'
    assert response.headers['x-request-id']
    assert response.headers['x-trace-run-id']
    assert 'chat.message_staged' in caplog.text
    assert data['content'] not in caplog.text


def test_foreign_or_missing_trip_cannot_send_or_read():
    app, session, _ = setup_client()
    session.scalar.return_value = None
    trip = str(uuid4())
    with TestClient(app) as client:
        assert client.post('/api/v1/chat/messages', json={'conversation_id': trip, 'content': 'Hello'}).status_code == 404
        assert client.get(f'/api/v1/chat/conversations/{trip}/messages').status_code == 404
        assert client.get(f'/api/v1/chat/conversations/{trip}').status_code == 404
        assert client.post(f'/api/v1/chat/conversations/{trip}/prepare-trip',
                           json={'trip_request': fixture('trip_request')}).status_code == 404
    session.add.assert_not_called()


def test_rejects_invalid_messages_and_missing_auth():
    app, session, _ = setup_client()
    with TestClient(app) as client:
        for body in ({'content': '  '}, {'content': 'a' * 10001}, {'content': 'Hello', 'role': 'assistant'}):
            assert client.post('/api/v1/chat/messages', json=body).status_code == 422
        app.dependency_overrides.pop(get_current_user_id)
        assert client.post('/api/v1/chat/messages', json={'content': 'Hello'}).status_code == 401
    session.add.assert_not_called()


def test_guest_session_owns_persisted_chat_without_a_bearer_token():
    app, session, _ = setup_client()
    app.dependency_overrides.pop(get_current_user_id)
    guest_id = uuid4()
    session.get.side_effect = lambda model, key: (
        AnonymousSessionRecord(anonymous_session_id=guest_id,
            expires_at=datetime.now(timezone.utc) + timedelta(days=1))
        if model is AnonymousSessionRecord else None)
    turn = TurnResult(empty_request(), 'Welcome!', planning=False)
    with patch('app.api.chat.run_turn', return_value=turn), TestClient(app) as client:
        response = client.post('/api/v1/chat/messages', headers={
            'X-Anonymous-Session-ID': str(guest_id)}, json={'content': 'Hello'})
    assert response.status_code == 201, response.text
    conversation = next(call.args[0] for call in session.add.call_args_list
                        if isinstance(call.args[0], ConversationRecord))
    assert conversation.user_id is None
    assert conversation.anonymous_session_id == guest_id


def test_prepare_complete_request_creates_trip_workflow_and_artifact_once():
    app, session, user = setup_client()
    conversation = ConversationRecord(conversation_id=uuid4(), user_id=user, trip_details={})
    trip = TripRecord(trip_id=uuid4(), user_id=user)
    workflow = WorkflowRequestRecord(request_id=uuid4(), trip_id=trip.trip_id)
    session.scalar.side_effect = [conversation, trip, workflow, None, conversation]
    # This is an actual structured request checked by Pydantic, not a mocked parser result.
    from support import confirmed_trip_request
    payload = TripRequest.model_validate(confirmed_trip_request()).model_dump(mode='json')
    with TestClient(app) as client:
        url = f'/api/v1/chat/conversations/{conversation.conversation_id}/prepare-trip'
        first = client.post(url, json={'trip_request': payload})
        assert first.status_code == 200, first.text
        second = client.post(url, json={'trip_request': payload})
        assert second.status_code == 200
        assert first.json() == second.json()
    rows = [call.args[0] for call in session.add.call_args_list]
    assert sum(isinstance(row, TripRecord) for row in rows) == 1
    assert sum(isinstance(row, WorkflowRequestRecord) for row in rows) == 1
    artifact = next(row for row in rows if isinstance(row, WorkflowArtifactRecord))
    assert artifact.payload == payload


def test_guest_tool_question_restores_context_and_replays_exact_receipt():
    from ai.interface import run_turn
    from app.db.models import ConversationTurnRecord
    from orchestrator_support import MockLLMAdapter, planning_call
    from test_graph_workflow import workflow

    app, session, _ = setup_client()
    app.dependency_overrides.pop(get_current_user_id)
    app.dependency_overrides[get_graph_orchestrator] = lambda: workflow()
    guest_id = uuid4()
    guest = AnonymousSessionRecord(anonymous_session_id=guest_id,
        expires_at=datetime.now(timezone.utc) + timedelta(days=1))
    headers = {'X-Anonymous-Session-ID': str(guest_id)}
    session.get.side_effect = lambda model, key: guest if model is AnonymousSessionRecord else None
    llm = MockLLMAdapter([planning_call()])
    composer = MockLLMAdapter([])

    async def scripted(*args, **kwargs):
        return await run_turn(*args, llm=llm, composer_llm=composer, **kwargs)

    with patch('app.api.chat.run_turn', side_effect=scripted), TestClient(app, headers=headers) as client:
        payload = dict(input_id=str(uuid4()), content='Lập lịch')
        path = '/api/v1/chat/messages'
        response = client.post(path, json=payload)
        assert response.status_code == 201, response.text
        first = response.json()
        assert first['tool_status'] == 'NEEDS_INPUT'
        question = first['questions'][0]
        assert question['items'][0]['no'] == 1
        assert first['assistant']['content'].startswith('1. ')
        rows = [call.args[0] for call in session.add.call_args_list]
        chat = next(row for row in rows if isinstance(row, ConversationRecord))
        chat.trip_details = {}
        receipt = next(row for row in rows if isinstance(row, ConversationTurnRecord))
        session.scalar.return_value = chat
        session.get.side_effect = lambda model, key: (guest if model is AnonymousSessionRecord else
            receipt if model is ConversationTurnRecord and key == receipt.input_id else None)
        refs = client.get('/api/v1/chat/conversations/' + first['conversation_id']).json()['turn_context']
        assert refs == dict(workflow_id=first['workflow_id'], episode_id=first['episode_id'],
            question_id=question['question_id'], expected_revision=1, expected_transitions=first['transitions'])
        assert client.post(path, json=payload).json() == first
        conflict = client.post(path, json=dict(content='Ngày mai', conversation_id=first['conversation_id'],
                                              **(refs | dict(question_id=str(uuid4())))))
        assert conflict.status_code == 409
        assert len(llm.requests) == 1 and not composer.requests


def test_authenticated_offer_reload_and_button_use_no_workflow_or_extra_llm():
    from unittest.mock import AsyncMock
    from ai.agents.destination.agent import CatalogDestinationAgent
    from ai.interface import run_turn
    from ai.orchestration.mock_workflow import mock_components
    from orchestrator_support import MockLLMAdapter
    from test_graph_workflow import workflow

    app, session, _ = setup_client()
    components = mock_components()
    catalog = AsyncMock()
    catalog.list_areas.return_value = ['da_lat']
    components.destination_agent = CatalogDestinationAgent(app.state.settings, catalog)
    app.dependency_overrides[get_graph_orchestrator] = lambda: workflow(components)
    llm = MockLLMAdapter([dict(kind='tools', tool_calls=[dict(id='offer', name='recommend_destination',
        arguments=dict(changes=[], destination_action='none',
                       ranked_areas=[dict(area_id='da_lat', reason='Mát mẻ')]))])])

    async def scripted(*args, **kwargs):
        return await run_turn(*args, llm=llm, composer_llm=MockLLMAdapter([]), **kwargs)

    with patch('app.api.chat.run_turn', side_effect=scripted), TestClient(app) as client:
        path = '/api/v1/chat/messages'
        first = client.post(path, json={'content': 'Đi đâu để nghỉ ngơi?'}).json()
        row = next(call.args[0] for call in session.add.call_args_list if isinstance(call.args[0], ConversationRecord))
        row.trip_details = {}
        session.scalar.return_value = row
        url = '/api/v1/chat/conversations/' + first['conversation_id']
        refs = client.get(url).json()['turn_context']
        assert client.get(url + '/checkpoint').json()['questions'] == first['questions']
        assert first['workflow_id'] is None and row.trip_id is None
        payload = dict(content='Đà Lạt', conversation_id=first['conversation_id'],
                       destination_option_id='da_lat', **refs)
        assert client.post(path, json=payload | {'destination_option_id': 'hue'}).status_code == 409
        result = client.post(path, json=payload).json()
        assert result['tool_status'] == 'DESTINATION_RESOLVED'
        assert client.get(url + '/checkpoint').json()['questions'] == []
        assert row.request_id is None and row.trip_id is None
        assert row.trip_request['destination']['city'] == 'Đà Lạt'
        assert len(llm.requests) == 1


def test_context_includes_interaction_revision_even_when_zero():
    from types import SimpleNamespace
    from app.api.chat import conversation_view
    app, session, user = setup_client()
    snapshot = dict(state=dict(request_id=str(uuid4())), interaction={'input_revision': 0})
    repo = MagicMock()
    repo.request.return_value = SimpleNamespace(graph_snapshot=snapshot)
    row = ConversationRecord(conversation_id=uuid4(), user_id=user, request_id=uuid4(),
                             trip_details={}, revision=3)
    refs = conversation_view(repo, row).turn_context
    assert refs.expected_input_revision == 0
    snapshot['interaction']['input_revision'] = 5
    assert conversation_view(repo, row).turn_context.expected_input_revision == 5


def test_delete_during_supplemental_search_returns_conflict():
    from types import SimpleNamespace
    app, session, user = setup_client()
    session.bind = SimpleNamespace(dialect=SimpleNamespace(name='postgresql'))
    row = ConversationRecord(conversation_id=uuid4(), user_id=user)
    session.scalar.side_effect = [row, False]
    with TestClient(app) as client:
        response = client.delete(f'/api/v1/chat/conversations/{row.conversation_id}')
    assert response.status_code == 409
    session.delete.assert_not_called()
