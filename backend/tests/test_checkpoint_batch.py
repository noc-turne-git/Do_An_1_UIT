"""Chat checkpoint regression tests against disposable PostgreSQL."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from threading import Event
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, select, text

from ai.agents.destination.agent import ExplicitDestinationAgent
from ai.interface import run_turn
from ai.workflows.clarification.clarification_answers import InvalidAnswer
from ai.workflows.clarification.clarification_policy import ClarificationPolicy
from ai.workflows.planning.mock_workflow import mock_components
from ai.workflows.planning.service import PlanTripService
from app.api.auth import get_current_user_id
from app.core.config import Settings
from app.db.models import (ClarificationAnswerRecord, ClarificationQuestionRecord,
                           WorkflowArtifactRecord, WorkflowRequestRecord)
from app.db.session import get_session
from app.main import create_app
from app.services.persistence import WorkflowPersistence
from app.services.planning import RouteData, planning_input
from app.services.workflow_factory import get_graph_orchestrator
from orchestrator_support import change, MockLLMAdapter, planning_call
from test_database import seed
from test_graph_workflow import execute, workflow
from test_planning_api import graph as planning_graph, one_day_request, route_data
from shared.contracts import TripRequest

pytestmark = pytest.mark.postgres
CHAT = '/api/v1/chat'


@pytest.fixture
def account(database, monkeypatch):
    owner = uuid4()
    with database.engine.begin() as connection:
        connection.execute(text('INSERT INTO auth.users(id) VALUES (:id)'), {'id': owner})
    app = create_app(Settings(_env_file=None, database_url=None))

    def graph():
        components = mock_components()
        components.destination_agent = ExplicitDestinationAgent()
        return workflow(components)

    app.dependency_overrides[get_graph_orchestrator] = graph
    app.dependency_overrides[get_current_user_id] = lambda: owner
    app.dependency_overrides[get_session] = database.session

    async def scripted(settings, **kwargs):
        kwargs['current_date'] = date(2026, 12, 17)
        message = kwargs['content']
        if not kwargs['previous']:
            changes = [change('destination.city', 'Nha Trang')]
            if '2 ngày' in message:
                changes.append(change('trip.duration_days', 2))
            call = planning_call(*changes)
        elif message == 'chưa biết':
            call = planning_call()
        elif message == '1. 2 ngày':
            call = planning_call(change('trip.duration_days', 2),
                bindings=[dict(item_no=1, paths=['trip.duration_days'], evidence='2 ngày')])
        else:
            call = planning_call(change('travelers.adults', None, 'DECLINED'),
                bindings=[dict(item_no=1, paths=['travelers.adults'], evidence=message)])
        return await run_turn(settings, llm=MockLLMAdapter([call]),
                              composer_llm=MockLLMAdapter([]), **kwargs)

    monkeypatch.setattr('app.api.chat.run_turn', scripted)
    return app, owner


def post_turn(client, message, previous=None, *, input_id=None):
    data = dict(input_id=str(input_id or uuid4()), content=message)
    if previous:
        data.update(conversation_id=previous['conversation_id'], expected_revision=previous['revision'],
                    workflow_id=previous['workflow_id'], expected_transitions=previous['transitions'],
                    question_id=previous['questions'][0]['question_id'], episode_id=previous['episode_id'])
    return client.post(CHAT + '/messages', json=data)


def reload_graph(database, owner, turn):
    with database.sessions.begin() as session:
        return WorkflowPersistence(session, owner).load_graph(UUID(turn['workflow_id']))


def test_checkpoint_round_trips(database, account):
    app, owner = account
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    previous = None
    checkpoints = []
    total_sql = 0
    with TestClient(app) as client:
        event.listen(database.engine, 'before_cursor_execute', record)
        try:
            for message, revision, counter in [('tôi muốn lập lịch đi Nha Trang', 1, 1),
                                               ('chưa biết', 2, 1), ('1. 2 ngày', 3, 2)]:
                statements.clear()
                response = post_turn(client, message, previous)
                assert response.status_code == 201, response.text
                turn = response.json()
                assert turn['tool_status'] == 'NEEDS_INPUT' and turn['error_code'] is None
                assert (turn['revision'], turn['clarification_round']) == (revision, counter)
                writes = [s for s in statements if s.startswith('UPDATE workflow_requests')
                          and 'graph_snapshot' in s.partition(' WHERE ')[0]]
                print('turn', revision, 'SQL', len(statements), 'snapshots', len(writes),
                      'savepoints', sum(s.startswith('SAVEPOINT') for s in statements))
                assert len(writes) == (0 if revision == 2 else 1)
                total_sql += len(statements)
                run = reload_graph(database, owner, turn)
                assert run.transitions == turn['transitions']
                assert run.checkpoints[:len(checkpoints)] == checkpoints
                if revision == 2:
                    assert run.checkpoints == checkpoints
                else:
                    assert len(run.checkpoints) > len(checkpoints)
                checkpoints = run.checkpoints
                previous = turn
        finally:
            event.remove(database.engine, 'before_cursor_execute', record)
    assert turn['questions'][0]['fields'] == ['travelers.adults', 'travelers.children']
    assert len(run.answers_history) == 1
    assert run.answers_history[0].resolved_fields == ['trip.duration_days']
    assert total_sql < 63 + 12 + 63  # Same three turns before batching, including savepoints.


def test_resume_with_new_limit_preserves_open_question(database, account):
    app, owner = account
    with TestClient(app) as client:
        first = post_turn(client, 'Nha Trang 2 ngày').json()
    previous = reload_graph(database, owner, first)
    maximum = previous.state.max_destination_rounds + 1
    with database.sessions.begin() as session:
        graph = workflow(persistence=WorkflowPersistence(session, owner),
                         clarification_policy=ClarificationPolicy(max_destination_rounds=maximum))
        asyncio.run(graph.run_turn(previous.outputs['request_parser'], previous=previous,
                                   current_date=date(2026, 12, 17)))
    restored = reload_graph(database, owner, first)
    assert restored.state.max_destination_rounds == restored.state.destination_episode.max_destination_rounds == maximum
    assert restored.pending_questions == previous.pending_questions
    assert restored.state.clarification_round == previous.state.clarification_round
    assert restored.checkpoints[:-1] == previous.checkpoints
    assert restored.checkpoints[-1] == restored.state


def stored_rows(database, request_id):
    with database.sessions.begin() as session:
        return [set(session.execute(select(*cols).where(model.request_id == request_id)).all())
                for model, cols in [
                    (WorkflowArtifactRecord, [WorkflowArtifactRecord.artifact_id]),
                    (ClarificationQuestionRecord, [ClarificationQuestionRecord.question_id,
                                                   ClarificationQuestionRecord.status]),
                    (ClarificationAnswerRecord, [ClarificationAnswerRecord.answer_id])]]


def test_reject_after_flush_restores_question_and_allows_retry(database, account, monkeypatch):
    app, owner = account
    staged = []
    finish = WorkflowPersistence.finish_graph

    def reject(self, run):
        finish(self, run)
        staged.append(run.state.clarification_round)
        raise InvalidAnswer('rejected after checkpoint flush')

    with TestClient(app) as client:
        first = post_turn(client, 'Nha Trang 2 ngày').json()
        before = reload_graph(database, owner, first)
        rows = stored_rows(database, before.state.request_id)
        with monkeypatch.context() as patch:
            patch.setattr(WorkflowPersistence, 'finish_graph', reject)
            rejected = post_turn(client, '1. chưa biết', first).json()
        assert staged == [2]
        assert rejected['error_code'] == 'INVALID_ANSWER'
        assert rejected['questions'] == first['questions']
        assert reload_graph(database, owner, first) == before
        assert stored_rows(database, before.state.request_id) == rows
        retry = post_turn(client, '1. chưa biết', rejected)
        assert retry.status_code == 201, retry.text
        assert retry.json()['clarification_round'] == 2
        assert len(reload_graph(database, owner, first).answers_history) == 1


@pytest.mark.parametrize('same_input', [False, True])
def test_concurrent_answers_only_advance_once(database, account, monkeypatch, same_input):
    from app.api import chat
    app, owner = account
    processing, release = Event(), Event()
    input_id = uuid4()
    original = chat.run_turn

    async def hold_first(*args, **kwargs):
        processing.set()
        assert await asyncio.to_thread(release.wait, 10)
        return await original(*args, **kwargs)

    # Bound a regression to a blocking SQL lock even on a single event loop.
    def limit_wait(session, transaction, connection):
        connection.exec_driver_sql("SET LOCAL lock_timeout = '3s'")

    with TestClient(app) as client:
        first = post_turn(client, 'Nha Trang 2 ngày').json()
        monkeypatch.setattr(chat, 'run_turn', hold_first)
        event.listen(database.sessions, 'after_begin', limit_wait)
        try:
            with ThreadPoolExecutor(max_workers=1) as pool:
                pending = pool.submit(post_turn, client, '1. chưa biết', first, input_id=input_id)
                try:
                    assert processing.wait(10)
                    stale = post_turn(client, '1. chưa biết', first, input_id=input_id if same_input else uuid4())
                finally:
                    release.set()
                accepted = pending.result()
        finally:
            event.remove(database.sessions, 'after_begin', limit_wait)
        assert (accepted.status_code, stale.status_code) == (201, 409)
        replay = post_turn(client, '1. chưa biết', first, input_id=input_id)
        assert replay.status_code == 201 and replay.json() == accepted.json()
        run = reload_graph(database, owner, first)
        assert run.transitions == accepted.json()['transitions']
        assert run.state.clarification_round == 2
        assert [str(a.question_id) for a in run.answers_history] == [first['questions'][0]['question_id']]
        assert str(run.pending_questions[0].question_id) == accepted.json()['questions'][0]['question_id']


def test_cancel_direct_graph_rolls_back_even_if_caller_commits(database, monkeypatch):
    owner, trip_id, request_id = seed(database)
    before = stored_rows(database, request_id)
    with database.sessions.begin() as session:
        persistence = WorkflowPersistence(session, owner)
        graph = workflow(persistence=persistence)

        def cancel(run, row):
            assert row.graph_snapshot is not None
            raise asyncio.CancelledError()

        with monkeypatch.context() as patch:
            patch.setattr(persistence, '_log_snapshot', cancel)
            with pytest.raises(asyncio.CancelledError):
                execute(graph, trip_id=trip_id, request_id=request_id)
    assert stored_rows(database, request_id) == before
    with database.sessions.begin() as session:
        row = session.get(WorkflowRequestRecord, request_id)
        assert row.graph_snapshot is None and row.active_episode_id is None
        persistence = WorkflowPersistence(session, owner)
        run = execute(workflow(persistence=persistence), trip_id=trip_id, request_id=request_id)
        assert persistence.load_graph(request_id).state == run.state


def test_cancel_solve_keeps_handoff_for_retry(database, monkeypatch):
    owner, trip_id, request_id = seed(database)
    graph = planning_graph()
    service = PlanTripService(graph)
    today = date(2026, 11, 4)
    with database.sessions.begin() as session:
        graph.persistence = WorkflowPersistence(session, owner)
        handoff = asyncio.run(service.run(TripRequest.model_validate(one_day_request()),
            current_date=today, trip_id=trip_id, request_id=request_id)).run
    key = handoff.state.artifacts.planning_input_id
    data = planning_input(handoff, RouteData.model_validate(route_data(key)))
    before = stored_rows(database, request_id)

    async def cancel(*args, **kwargs):
        raise asyncio.CancelledError()

    with database.sessions.begin() as session, monkeypatch.context() as patch:
        graph.persistence = WorkflowPersistence(session, owner)
        patch.setattr(service, 'run', cancel)
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(service.solve(handoff, data, today))
    assert stored_rows(database, request_id) == before
    assert handoff.state.artifacts.planning_input_id == key
    with database.sessions.begin() as session:
        graph.persistence = WorkflowPersistence(session, owner)
        restored = graph.persistence.load_graph(request_id)
        assert restored.state.artifacts.planning_input_id == key
        solved = asyncio.run(service.solve(restored, data, today))
        assert solved.state.status == 'completed' and solved.outputs['validator'].is_valid
