import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from app.api.auth import get_current_user_id
from app.core.config import Settings
from app.db.models import AnonymousSessionRecord, MessageRecord, TripRecord, ConversationRecord
from app.db.session import get_session
from app.main import create_app
from app.services.workflow_factory import get_graph_orchestrator
from shared.contracts import TripRequest
from ai.workflows.planning.mock_workflow import fixture
from ai.workflows.request_updates import empty_request
from ai.workflows.turns import TurnResult
from app.db.models import WorkflowRequestRecord, WorkflowArtifactRecord
from test_itinerary_modification import graph_data, trip  # noqa: F401


def setup_client(settings=None):
    app = create_app(settings or Settings(_env_file=None))
    session = MagicMock()
    session.bind = None
    session.get.return_value = None
    session.execute.return_value.first.return_value = None
    user = uuid4()
    app.dependency_overrides[get_current_user_id] = lambda: user
    app.dependency_overrides[get_session] = lambda: session
    app.dependency_overrides[get_graph_orchestrator] = lambda: MagicMock()
    def fill_defaults():
        for sequence, call in enumerate(session.add.call_args_list, 1):
            row = call.args[0]
            if isinstance(row, MessageRecord):
                row.created_at = datetime.now(timezone.utc)
                row.memory_seq = sequence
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
    assert data['assistant']['planning_turn'] is False
    assert response.headers['x-request-id']
    assert response.headers['x-trace-run-id']
    assert 'chat.message_staged' in caplog.text
    assert data['content'] not in caplog.text


def test_place_lookup_returns_the_existing_trip_as_its_baseline():
    from ai.schemas.place_contracts import PlaceTurnState
    from app.db.models import ConversationTurnRecord
    from support import confirmed_trip_request

    app, session, user = setup_client()
    trip = TripRequest.model_validate(confirmed_trip_request())
    conversation = ConversationRecord(conversation_id=uuid4(), user_id=user, revision=0,
                                      trip_request=trip.model_dump(mode='json'))
    session.scalar.return_value = conversation
    reply = 'Có vé vào cửa.'
    turn = TurnResult(trip, reply=reply, tool_status='FOUND', planning=False, place_lookup=PlaceTurnState())
    with patch('app.api.chat.run_turn', return_value=turn), TestClient(app) as client:
        response = client.post('/api/v1/chat/messages', json={
            'conversation_id': str(conversation.conversation_id), 'content': 'Có vé vào cửa không?',
        })
    assert response.status_code == 201, response.text
    data = response.json()
    receipt, = [call.args[0] for call in session.add.call_args_list if isinstance(call.args[0], ConversationTurnRecord)]
    assert data['assistant']['previous_trip_snapshot'] == data['trip_request'] == conversation.trip_request
    assert receipt.response_payload['assistant'] == data['assistant']
    assert data['assistant']['content'] == reply


def test_cost_receipt_reaches_the_next_turn_without_changing_the_trip():
    from ai.schemas.place_contracts import CostContext, CostPlaceFact, PlaceReceipt, PlaceReference
    from support import confirmed_trip_request

    app, session, user = setup_client()
    trip = TripRequest.model_validate(confirmed_trip_request()).model_dump(mode='json')
    conversation = ConversationRecord(conversation_id=uuid4(), user_id=user, revision=0, trip_request=trip)
    session.scalar.return_value = conversation
    hotel, museum = (PlaceReference(place_id=key, name=key, reference_id=f'ref:{key}', source='catalog')
                     for key in ('hotel', 'museum'))
    cost = CostContext(places=[CostPlaceFact(reference=hotel, nights=3)], adults=4, trip_facts='[]')
    receipt = PlaceReceipt(conversation_id=str(conversation.conversation_id), revision=0,
                           assistant_message_id=str(uuid4()), recent=museum, cost=cost)
    turn = TurnResult(TripRequest.model_validate(trip), reply='OK', planning=False)
    with (patch('app.api.chat.run_turn', return_value=turn) as run_turn, TestClient(app) as client,
          patch('app.api.chat.load_place_receipt', return_value=receipt)):
        response = client.post('/api/v1/chat/messages', json={
            'conversation_id': str(conversation.conversation_id), 'content': 'Thêm một đêm thì sao?'})
    assert response.status_code == 201, response.text
    assert run_turn.call_args.kwargs['cost_context'] == cost
    assert [ref.place_id for ref in run_turn.call_args.kwargs['place_refs']] == ['museum', 'hotel']
    assert conversation.trip_request == trip and 'cost' not in response.text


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


@pytest.mark.parametrize('legacy_summary', [False, True])
@pytest.mark.parametrize('latest_baseline', ['history', 'receipt', 'legacy_lookup'])
def test_history_returns_assistant_snapshots_with_baseline_for_first_visible_turn(legacy_summary, latest_baseline):
    from sqlalchemy.dialects import postgresql
    from support import confirmed_trip_request

    app, session, user = setup_client()
    conversation_id = uuid4()
    conversation = ConversationRecord(conversation_id=conversation_id, user_id=user)
    previous = TripRequest.model_validate(confirmed_trip_request()).model_dump(mode='json')
    current = TripRequest.model_validate({
        **previous, 'budget': {**previous['budget'], 'amount': 8_000_000},
    }).model_dump(mode='json')
    user_message, old_reply, new_reply = [
        MessageRecord(message_id=uuid4(), conversation_id=conversation_id, role=role,
                      content=role, created_at=datetime.now(timezone.utc))
        for role in ('user', 'assistant', 'assistant')
    ]
    session.scalar.return_value = conversation
    session.scalars.return_value = [new_reply, old_reply, user_message]
    old_itinerary_id, new_itinerary_id = str(uuid4()), str(uuid4())
    budget = {'currency': 'VND', 'days': [{'day': 1, 'day_total_cost': {'min': 50000, 'max': 80000},
                                         'price_status': 'ESTIMATED'}], 'budget_cost_categories': None}
    itinerary_display = 'Lịch trình chuyến đi\nNgày 1 · 21/12/2026'
    old_summary = MessageRecord(message_id=uuid4(), conversation_id=conversation_id, role='assistant',
                                content=itinerary_display, created_at=datetime.now(timezone.utc))
    if legacy_summary:
        session.scalars.return_value.insert(1, old_summary)
    session.execute.return_value = [
        SimpleNamespace(assistant_id=str(old_reply.message_id), trip_snapshot=previous,
                        previous_trip_snapshot=previous, message_itinerary_id=None,
                        has_message_itinerary=False, itinerary_budget_source=budget,
                        planning_turn=None, favorite_card=None, favorite_resolution=None,
                        preference_card=None, preference_resolution=None, suggestion_card=None, suggestion_resolution=None, next_trip_offer=None, next_trip_resolution=None,
                        turn_baseline=None, tool_status=None,
                        itinerary_turn=1, legacy_itinerary_id=old_itinerary_id, itinerary_display=None,
                        legacy_summary_id=str(old_summary.message_id) if legacy_summary else None,
                        legacy_summary_content=old_summary.content if legacy_summary else None),
        SimpleNamespace(assistant_id=str(new_reply.message_id), trip_snapshot=current,
                        previous_trip_snapshot=previous,
                        message_itinerary_id=None if latest_baseline == 'legacy_lookup' else new_itinerary_id,
                        has_message_itinerary=True, itinerary_budget_source=budget,
                        planning_turn=latest_baseline != 'legacy_lookup', favorite_card=None, favorite_resolution=None,
                        preference_card=None, preference_resolution=None, suggestion_card=None, suggestion_resolution=None, next_trip_offer=None, next_trip_resolution=None,
                        turn_baseline=json.dumps(current) if latest_baseline == 'receipt' else None,
                        tool_status='FOUND' if latest_baseline == 'legacy_lookup' else None,
                        itinerary_turn=1, legacy_itinerary_id=new_itinerary_id, itinerary_display=itinerary_display,
                        legacy_summary_id=None, legacy_summary_content=None),
    ]
    with TestClient(app) as client:
        response = client.get(f'/api/v1/chat/conversations/{conversation_id}/messages?limit=4')
    assert response.status_code == 200, response.text
    session.execute.call_args.args[0].compile(dialect=postgresql.dialect())
    user_view, old_view, *summaries, new_view = response.json()
    assert user_view['trip_snapshot'] is None
    assert old_view['trip_snapshot'] == old_view['previous_trip_snapshot'] == previous
    assert old_view['planning_turn'] is None
    assert new_view['trip_snapshot'] == current
    assert new_view['planning_turn'] is (latest_baseline != 'legacy_lookup')
    assert new_view['previous_trip_snapshot'] == (None if latest_baseline == 'history' else current)
    assert old_view['itinerary_id'] == (None if legacy_summary else old_itinerary_id)
    assert old_view['itinerary_display'] is None
    assert [summary['content'] for summary in summaries] == ([itinerary_display] if legacy_summary else [])
    if legacy_summary:
        assert summaries[0]['itinerary_id'] == old_itinerary_id
        assert summaries[0]['itinerary_budget'] == budget
    if latest_baseline == 'legacy_lookup':
        assert new_view['itinerary_id'] is new_view['itinerary_display'] is new_view['itinerary_budget'] is None
    else:
        assert new_view['itinerary_id'] == new_itinerary_id and new_view['itinerary_display'] == itinerary_display
        assert new_view['itinerary_budget'] == budget
    assert new_view['content'] == new_reply.content


@pytest.mark.parametrize('planning', [True, False])
def test_only_planning_turns_publish_an_accepted_itinerary_to_the_assistant_message(planning):
    from app.db.models import ConversationTurnRecord
    from ai.workflows.planning.mock_workflow import mock_components
    from shared.contracts import Itinerary
    from support import confirmed_trip_request
    from test_graph_workflow import execute, workflow

    app, session, _ = setup_client()
    components = mock_components()

    async def plan(planning_input):
        return Itinerary.model_validate({**fixture('itinerary'), 'trip_id': planning_input.trip_id})

    components.planning_engine.plan = plan
    run = execute(workflow(components), confirmed_trip_request())
    run.planning_outcome = 'completed'
    assert run.final_result is not None and run.explanation == run.outputs['explainer']
    reply = 'Mình đã lập lịch cho chuyến đi.'
    turn = TurnResult(run.outputs['request_parser'], run=run, reply=reply, planning=planning,
                      tool_status='COMPLETED' if planning else 'FOUND')

    with patch('app.api.chat.run_turn', return_value=turn), TestClient(app) as client:
        response = client.post('/api/v1/chat/messages', json={'content': 'Lập lịch chuyến đi'})

    assert response.status_code == 201, response.text
    body = response.json()
    messages = [call.args[0] for call in session.add.call_args_list if isinstance(call.args[0], MessageRecord)]
    receipt, = [call.args[0] for call in session.add.call_args_list if isinstance(call.args[0], ConversationTurnRecord)]
    assert [message.content for message in messages if message.role == 'assistant'] == [reply]
    assert body['trip_summary'] is None
    assert body['itinerary_id'] == str(run.state.artifacts.itinerary_id)
    preview = body['itinerary_preview']
    activity = run.final_result.days[0].activities[0]
    candidate = next(item for item in run.outputs['place_agent'] if item.place_id == activity.place_id)
    assert preview['place_names'][activity.place_id] == candidate.name
    assert preview['details']['place_coordinates'][activity.place_id] == [
        candidate.location.latitude, candidate.location.longitude,
    ]
    assert receipt.response_payload['itinerary_preview'] == preview
    if planning:
        assert body['assistant']['itinerary_id'] == body['itinerary_id']
        assert body['assistant']['itinerary_display'] == run.explanation
        assert body['assistant']['itinerary_budget']['days'][0]['day'] == run.final_result.days[0].day
    else:
        assert body['assistant']['itinerary_id'] is body['assistant']['itinerary_display'] is None
        assert body['assistant']['itinerary_budget'] is None
    assert receipt.response_payload['assistant'] == body['assistant']


def test_reading_a_saved_itinerary_shows_exactly_one_card_and_other_turns_show_none(trip):  # noqa: F811
    from ai.interface import run_turn
    from orchestrator_support import MockLLMAdapter, finish, planning_call

    graph, _, _, run = trip
    app, session, _ = setup_client()
    app.dependency_overrides.pop(get_current_user_id)
    app.dependency_overrides[get_graph_orchestrator] = lambda: graph
    itinerary_id = str(run.state.artifacts.itinerary_id)
    guest = AnonymousSessionRecord(anonymous_session_id=uuid4(), expires_at=datetime.now(timezone.utc) + timedelta(days=1))
    session.get.side_effect = lambda model, key: guest if model is AnonymousSessionRecord else None
    conversation = ConversationRecord(conversation_id=uuid4(), anonymous_session_id=guest.anonymous_session_id, trip_details={},
        revision=1, trip_request=run.outputs['request_parser'].model_dump(mode='json'),
        guest_graph_snapshot=run.model_dump(mode='json'))
    session.scalar.return_value = conversation
    scripts = [[planning_call(action='read_result'), finish()], [finish('information')]]
    composer = MockLLMAdapter([dict(kind='final', output=dict(text='Đây là lịch của bạn.'))])

    async def scripted(*args, **kwargs):
        return await run_turn(*args, llm=MockLLMAdapter(scripts.pop(0)), composer_llm=composer, **kwargs)

    with (patch('app.api.chat.run_turn', side_effect=scripted),
          TestClient(app, headers={'X-Anonymous-Session-ID': str(guest.anonymous_session_id)}) as client):
        def send(content):
            refs = client.get(f'/api/v1/chat/conversations/{conversation.conversation_id}').json()['turn_context']
            response = client.post('/api/v1/chat/messages', json=dict(
                content=content, conversation_id=str(conversation.conversation_id), **refs))
            assert response.status_code == 201, response.text
            return response.json()

        read, other = send('Xem lại lịch'), send('Cảm ơn nhé')
    assert read['assistant']['content'].startswith('Đây là lịch của bạn.') and read['trip_summary'] is None
    assert read['assistant']['itinerary_id'] == read['itinerary_id'] == itinerary_id
    assert read['assistant']['itinerary_display'] == run.explanation
    assert read['assistant']['itinerary_budget'] is not None
    assert other['itinerary_id'] == itinerary_id
    assert other['assistant']['itinerary_id'] is other['assistant']['itinerary_display'] is None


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
        assert first['assistant']['content'] == question['items'][0]['text']
        rows = [call.args[0] for call in session.add.call_args_list]
        chat = next(row for row in rows if isinstance(row, ConversationRecord))
        chat.trip_details = {}
        receipt = next(row for row in rows if isinstance(row, ConversationTurnRecord))
        session.scalar.return_value = chat
        session.get.side_effect = lambda model, key: (guest if model is AnonymousSessionRecord else
            receipt if model is ConversationTurnRecord and key == receipt.input_id else None)
        refs = client.get('/api/v1/chat/conversations/' + first['conversation_id']).json()['turn_context']
        checkpoint = client.get('/api/v1/chat/conversations/' + first['conversation_id'] + '/checkpoint')
        assert checkpoint.status_code == 200
        assert checkpoint.json()['trip_request'] == first['trip_request'] == chat.trip_request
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
    from ai.workflows.planning.mock_workflow import mock_components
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
        checkpoint = client.get(url + '/checkpoint').json()
        assert checkpoint['questions'] == first['questions']
        assert checkpoint['trip_request'] == first['trip_request']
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
