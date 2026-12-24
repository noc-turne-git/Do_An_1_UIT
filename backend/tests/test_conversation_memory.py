import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text

from ai.agents.llm import MockLLMAdapter
from ai.interface import build_orchestrator, run_turn
from ai.schemas.chat_memory import RollingSummary, SummaryUpdate
from app.db.models import ConversationRecord, ConversationTurnRecord, MessageRecord
from app.repositories.conversation_memory import ConversationMemoryRepository

pytestmark = pytest.mark.postgres


def test_memory_migration_backfills_legacy_messages_and_continues_sequence(database):
    with database.engine.connect() as connection:
        chat = {'chat': database.pre_memory_chat_id}
        rows = connection.execute(text("""
            SELECT role, content, memory_seq FROM messages
            WHERE conversation_id = :chat ORDER BY memory_seq
        """), chat).all()
        assert [row[:2] for row in rows] == [('user', 'legacy-user'), ('assistant', 'legacy-reply')]
        assert 0 < rows[0].memory_seq < rows[1].memory_seq
        state = connection.execute(text("""
            SELECT rolling_summary, summary_upto_seq FROM conversations WHERE conversation_id = :chat
        """), chat).one()
        assert state == (None, 0)
        sequence = connection.execute(text("""
            INSERT INTO messages(conversation_id, role, content) VALUES (:chat, 'user', 'fresh')
            RETURNING memory_seq
        """), chat).scalar_one()
        assert sequence > rows[1].memory_seq


def test_memory_repository_windows_scope_and_compare_and_swap(database):
    with database.sessions() as session:
        chat = ConversationRecord(user_id=database.pre_upgrade_user_id)
        private = ConversationRecord(user_id=database.pre_upgrade_user_id)
        session.add_all([chat, private])
        session.flush()
        for index in range(12):
            user = MessageRecord(message_id=uuid4(), conversation_id=chat.conversation_id,
                                 role='user', content=f'user {index}')
            assistant = MessageRecord(message_id=uuid4(), conversation_id=chat.conversation_id,
                                      role='assistant', content=f'reply {index}')
            session.add_all([
                user,
                MessageRecord(conversation_id=private.conversation_id, role='assistant', content='other chat'),
                assistant,
            ])
            if index == 0:
                session.flush()
                session.add(ConversationTurnRecord(input_id=uuid4(), conversation_id=chat.conversation_id,
                    message_id=user.message_id, input_payload={}, response_payload={
                        'assistant': {'message_id': str(assistant.message_id), 'itinerary_id': str(uuid4())},
                    }))
        orphan = MessageRecord(message_id=uuid4(), conversation_id=chat.conversation_id,
                               role='user', content='unfinished')
        session.add(orphan)
        session.flush()
        repo = ConversationMemoryRepository(session, chat)
        snapshot = repo.load(before=orphan.memory_seq)
        assert snapshot.threshold_reached
        assert [turn.user.content for turn in snapshot.oldest] == ['user 0', 'user 1', 'user 2']
        assert [turn.assistant.content for turn in snapshot.recent] == [f'reply {i}' for i in range(6, 12)]
        assert [turn.user.content for turn in snapshot.important] == ['user 0']
        summary = RollingSummary(user_needs=[], verified_facts=[], actions_taken=[], pending_actions=[], next_steps=[])
        candidate = SummaryUpdate(expected_cursor=0, cursor=snapshot.oldest[-1].end_sequence, summary=summary)
        assert repo.save(candidate)
        assert not repo.save(candidate)
        session.refresh(chat)
        assert repo.load().oldest[0].user.content == 'user 3'
        assert repo.load().important == ()
        assert not ConversationMemoryRepository(session, private).save(candidate)


def test_chat_compacts_multiple_batches_falls_back_and_replays_receipt(database, monkeypatch):
    from fastapi.testclient import TestClient
    from app.api.auth import get_current_user_id
    from app.core.config import Settings
    from app.db.session import get_session
    from app.main import create_app
    from app.services.workflow_factory import get_graph_orchestrator

    user = uuid4()
    with database.engine.begin() as connection:
        connection.execute(text('INSERT INTO auth.users(id) VALUES (:id)'), {'id': user})
    processing, release = Event(), Event()

    class Summarizer:
        calls = []

        async def respond(self, request):
            assert not request.tools
            data = request.messages[1]['content']
            batch = data['new_messages']
            self.calls.append([message['sequence'] for message in batch])
            if len(self.calls) == 1:
                processing.set()
                assert await asyncio.to_thread(release.wait, 10)
            if len(self.calls) == 2:
                raise TimeoutError()
            previous = data['previous_summary'] or {key: [] for key in RollingSummary.model_fields}
            first = batch[0]
            previous['user_needs'].append({'text': first['content'], 'source_seqs': [first['sequence']]})
            return {'kind': 'final', 'output': previous, 'token_usage': {'input_tokens': 120, 'output_tokens': 40}}

    summarizer = Summarizer()
    main = MockLLMAdapter([{'kind': 'final', 'output': {'kind': 'conversation', 'reply': 'Đã ghi nhận', 'response_instruction': ''}}] * 14)

    async def scripted(*args, **kwargs):
        return await run_turn(*args, **kwargs, llm=main, summarizer_llm=summarizer)

    monkeypatch.setattr('app.api.chat.run_turn', scripted)
    app = create_app(Settings(_env_file=None, llm_provider='mock'))
    app.dependency_overrides[get_current_user_id] = lambda: user
    app.dependency_overrides[get_session] = database.session
    app.dependency_overrides[get_graph_orchestrator] = lambda: build_orchestrator(app.state.settings)

    def state(conversation_id):
        with database.sessions() as session:
            chat = session.get(ConversationRecord, UUID(conversation_id))
            assert chat.trip_id is None and chat.request_id is None
            return chat.summary_upto_seq, chat.rolling_summary

    with TestClient(app) as client:
        conversation_id = None
        for n in range(1, 15):
            payload = {'conversation_id': conversation_id, 'input_id': str(uuid4()), 'content': f'Sở thích {n}'}
            if n == 10:
                with ThreadPoolExecutor(max_workers=1) as pool:
                    pending = pool.submit(client.post, '/api/v1/chat/messages', json=payload)
                    try:
                        assert processing.wait(10)
                        concurrent = client.post('/api/v1/chat/messages', json={**payload, 'input_id': str(uuid4())})
                        assert concurrent.status_code == 409
                    finally:
                        release.set()
                    response = pending.result()
            else:
                response = client.post('/api/v1/chat/messages', json=payload)
            assert response.status_code == 201, response.text
            conversation_id = response.json()['conversation_id']
            if n == 9:
                assert summarizer.calls == []
            if n == 10:
                first_cursor, first_summary = state(conversation_id)
                assert first_cursor == summarizer.calls[0][-1]
            if n == 13:
                assert state(conversation_id) == (first_cursor, first_summary)
                projection = main.requests[-1].messages[1]['content']
                assert projection['rolling_summary']['sections']['user_needs'][0]['text'] == 'Sở thích 1'
                assert len(projection['history']) == 12
        second_cursor, second_summary = state(conversation_id)
        assert second_cursor == summarizer.calls[2][-1] > first_cursor
        assert [entry['text'] for entry in second_summary['user_needs']] == ['Sở thích 1', 'Sở thích 4']
        assert summarizer.calls[0][-1] < summarizer.calls[1][0]
        assert summarizer.calls[1] == summarizer.calls[2]
        assert client.post('/api/v1/chat/messages', json=payload).json() == response.json()
        assert len(summarizer.calls) == 3 and len(main.requests) == 14
        raw = client.get(f'/api/v1/chat/conversations/{conversation_id}/messages')
        assert len(raw.json()) == 28
        assert {msg['content'] for msg in raw.json() if msg['role'] == 'user'} == {
            f'Sở thích {i}' for i in range(1, 15)}
        app.dependency_overrides[get_current_user_id] = uuid4
        assert client.get(f'/api/v1/chat/conversations/{conversation_id}/messages').status_code == 404
        assert client.post('/api/v1/chat/messages', json={
            'conversation_id': conversation_id, 'content': 'Đọc tóm tắt'}).status_code == 404
        assert len(summarizer.calls) == 3 and len(main.requests) == 14
