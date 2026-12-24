"""PostgreSQL checks for the planning migration and operation transaction boundaries."""
from concurrent.futures import ThreadPoolExecutor
import asyncio
import os
from datetime import date
from uuid import UUID, uuid4
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select, update

from ai.schemas.interaction_contracts import (
    InteractionAnswer, InteractionQuestion, SearchUsage, SupplementalSearchRequest, SupplementalSearchResult,
)
from ai.workflows.planning.search_quota import SearchLimits
from ai.workflows.planning.mock_workflow import fixture
from ai.planning.routing_matrix import HaversineRoutingMatrix
from ai.schemas.interaction_contracts import SearchPurpose
from app.db.models import ItineraryDayRecord, PlaceRecord, SupplementalOperationRecord
from app.core.config import Settings
from app.repositories.artifacts import ArtifactRepository
from app.repositories.clarifications import ClarificationRepository
from app.repositories.supplemental_operations import SupplementalOperationRepository
from app.repositories.workflows import RequestRepository
from app.services.persistence import WorkflowPersistence
from shared.contracts import AnswerHistory, PendingQuestion, SelectionPolicy, TripRequest
from shared.errors import ApplicationError
from conftest import bootstrap_database
from test_database import seed
from test_interaction_contracts import batch_payload
from test_planning_handoff import build, candidate, graph_data
from test_hotel_workflow import hotel_fixture
from test_hotel_import import dataset  # noqa: F401
from test_budget_prices import snapshot  # noqa: F401


def script_trip_decisions(monkeypatch, decisions):
    """Stub the chat decision only. Exercise the real tool, graph and SQL transactions."""
    from ai.orchestration.context import TurnContext
    from ai.schemas.trip_tools import PlanTripArgs
    from ai.workflows.planning.service import PlanTripService
    from orchestrator_support import change

    async def orchestrate(settings, graph, *, place_reader=None, place_resolver=None,
                          favorite_adapter=None, preference_adapter=None, next_trip_adapter=None,
                          preference_reference=None, **kwargs):
        proposed = await decisions()
        previous = kwargs['previous']
        changes = []
        if previous is None:
            kwargs['seed'] = proposed
        else:
            old = previous.outputs['request_parser']
            for group, name in [('budget', 'amount'), ('preferences', 'transport_modes')]:
                value = getattr(getattr(proposed, group), name)
                if value != getattr(getattr(old, group), name):
                    changes.append(change(f'{group}.{name}', value))
        context = TurnContext(**kwargs)
        args = PlanTripArgs(action='itinerary_modification' if changes else 'itinerary_planning', changes=changes)
        return await PlanTripService(graph, next_trip=next_trip_adapter).update(context, args)

    monkeypatch.setattr('ai.orchestration.llm_orchestrator.orchestrate', orchestrate)


@pytest.fixture(scope="module")
def workflow_db():
    url = os.getenv("INTERACTION_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set INTERACTION_TEST_DATABASE_URL to a dedicated empty local PostgreSQL database")
    from alembic import command

    db, config = bootstrap_database(url)
    command.upgrade(config, "canonical@head")
    yield db
    db.dispose()


@pytest.mark.postgres
def test_checkpoint_restores_the_conversations_own_latest_completed_itinerary(workflow_db):
    from app.api.auth import ChatPrincipal
    from app.api.chat import current_checkpoint
    from app.db.models import ConversationTurnRecord, MessageRecord
    from app.services.conversations import ConversationRepository

    user, _, _ = seed(workflow_db)
    principal = ChatPrincipal(user_id=user)
    itinerary = fixture("itinerary")
    first, second, foreign = (str(uuid4()) for _ in range(3))
    with workflow_db.sessions.begin() as session:
        repo = ConversationRepository(session, principal)
        chat, other, empty = repo.create(), repo.create(), repo.create()
        completed = lambda key: {"planning_outcome": "completed", "itinerary": itinerary, "itinerary_id": key}
        for conversation, payload in (
            (chat, completed(first)), (chat, completed(second)), (other, completed(foreign)),
            (chat, {"planning_outcome": "infeasible", "itinerary": None, "itinerary_id": None}),
            (chat, {"assistant": {"route_result": {"status": "COMPLETED"}}}), (chat, None),
        ):
            message = MessageRecord(message_id=uuid4(), conversation_id=conversation.conversation_id,
                                    role="user", content="turn")
            session.add(message)
            session.flush()
            session.add(ConversationTurnRecord(input_id=uuid4(), conversation_id=conversation.conversation_id,
                                               message_id=message.message_id, input_payload={}, response_payload=payload))
        session.flush()
        restored = {row.conversation_id: current_checkpoint(row.conversation_id, principal, session).latest_itinerary
                    for row in (chat, other, empty)}
        assert str(restored[chat.conversation_id].itinerary_id) == second
        assert str(restored[other.conversation_id].itinerary_id) == foreign
        assert restored[empty.conversation_id] is None


@pytest.mark.postgres
def test_child_age_question_history_follows_conversation_not_workflow(workflow_db):
    from app.api.auth import ChatPrincipal
    from app.db.models import ConversationTurnRecord
    from app.services.conversations import ConversationRepository

    user, _, workflow = seed(workflow_db)
    with workflow_db.sessions.begin() as session:
        repo = ConversationRepository(session, ChatPrincipal(user_id=user))
        chat = repo.create()
        separate_chat = repo.create()
        assert not repo.child_ages_asked(chat)
        session.add(ConversationTurnRecord(
            input_id=uuid4(), conversation_id=chat.conversation_id, request_id=workflow,
            input_payload={}, response_payload={"questions": [
                {"kind": "planning_interaction", "fields": ["travelers.children_ages"], "status": "open"},
            ]},
        ))
        assert repo.child_ages_asked(chat)
        assert not repo.child_ages_asked(separate_chat)


@pytest.mark.postgres
def test_planning_question_budget_rebind_and_rollback(workflow_db):
    user, _, workflow = seed(workflow_db)
    with workflow_db.sessions.begin() as session:
        repo = ClarificationRepository(session, user)
        episode = repo.start_episode(workflow, SelectionPolicy())
    identifier = uuid4()
    typed = InteractionQuestion.model_validate({
        "question_id": identifier, "input_revision": 0, "dependency_fingerprint": "basis",
        "issue": "MUST_VISIT_IDENTITY", "evidence": {"kind": "reference", "reference": "M"},
        "fields": ["destination.must_visit"],
    })
    question = PendingQuestion(question="Điểm bắt buộc?", fields=typed.fields, kind="planning_interaction",
                               question_id=identifier, episode_id=episode.episode_id, status="open",
                               round=1, interaction=typed.model_dump(mode="json"))
    with workflow_db.sessions() as session:
        ClarificationRepository(session, user).issue(workflow, question)
        session.rollback()
    with workflow_db.sessions.begin() as session:
        repo = ClarificationRepository(session, user)
        assert repo.questions(workflow, open_only=True) == []
        assert repo.request(workflow).planning_question_round == 0
        repo.issue(workflow, question)
    with workflow_db.sessions.begin() as session:
        repo = ClarificationRepository(session, user)
        rebound = repo.rebind_planning_question(workflow, identifier, fingerprint="basis", input_revision=1)
        assert (rebound.question_id, rebound.round, rebound.interaction["input_revision"]) == (identifier, 1, 1)
        request = repo.request(workflow)
        assert (request.planning_question_round, request.clarification_round, request.destination_round) == (1, 0, 0)
        answer = InteractionAnswer(question_id=identifier, expected_input_revision=1, action={"kind": "decline"})
        accepted = AnswerHistory(
            answer_id=uuid4(), question_id=identifier, episode_id=episode.episode_id, round=1,
            kind="planning_interaction", asked_fields=question.fields, question=question.question,
            answer_raw="Giữ nguyên", resolved_fields=[], declared_unknown_fields=[],
            interaction=answer.model_dump(mode="json"),
        )
        repo.answer(workflow, accepted)
        assert not repo.questions(workflow, open_only=True)
        assert repo.answers(workflow) == [accepted]

    def next_question(round_number):
        identity = uuid4()
        return PendingQuestion.model_validate(question.model_dump() | {
            "question_id": identity, "round": round_number,
            "interaction": question.interaction | {"question_id": str(identity)},
        })

    def issue_concurrently(draft):
        try:
            with workflow_db.sessions.begin() as session:
                return ClarificationRepository(session, user).issue(workflow, draft)
        except ApplicationError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        concurrent = list(pool.map(issue_concurrently, (next_question(2), next_question(2))))
    assert sum(item is not None for item in concurrent) == 1
    with workflow_db.sessions.begin() as session:
        repo = ClarificationRepository(session, user)
        assert repo.request(workflow).planning_question_round == 2
        repo.supersede_questions(workflow)
        repo.issue(workflow, next_question(3))
        repo.supersede_questions(workflow)
        with pytest.raises(ApplicationError, match="budget exhausted"):
            repo.issue(workflow, next_question(4))


def prepare_operation(db, batch_payload):
    user, _, workflow = seed(db)
    batch = SupplementalSearchRequest.model_validate(batch_payload | {
        "workflow_id": workflow, "operation_id": uuid4(),
    })
    with db.sessions.begin() as session:
        request = RequestRepository(session, user).request(workflow, lock=True)
        request.graph_snapshot = {
            "state": {"request_id": str(workflow), "artifacts": {
                "candidates_id": str(batch.pool_artifact_id), "time_constraints_id": str(batch.time_constraints_artifact_id),
                "destination_result_id": str(batch.targets[0].area.destination_artifact_id),
            }},
            "interaction": {"input_revision": 0},
        }
    return user, workflow, batch


@pytest.mark.postgres
def test_one_dispatch_replay_and_late_result(workflow_db, batch_payload):
    user, workflow, batch = prepare_operation(workflow_db, batch_payload)
    limits = SearchLimits(batches_per_revision=1, new_candidates_per_batch=2)
    capability = SearchUsage(catalog_queries=1)

    def claim():
        with workflow_db.sessions.begin() as session:
            row, granted = SupplementalOperationRepository(session, user).claim(batch, limits, capability=capability)
            return row.operation_id, granted

    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = list(pool.map(lambda _: claim(), range(2)))
    assert sorted(claims) == [(batch.operation_id, False), (batch.operation_id, True)]
    next_target = batch.targets[0].model_copy(update={"target_id": "another"})
    alternative_batch = batch.model_copy(update={"operation_id": uuid4(), "targets": [next_target]})
    with workflow_db.sessions.begin() as session:
        assert SupplementalOperationRepository(session, user).claim(
            alternative_batch, limits, capability=capability) == (None, False)
    with workflow_db.sessions.begin() as session:
        assert SupplementalOperationRepository(session, user).start(workflow, batch.operation_id) == batch
    with workflow_db.sessions.begin() as session:
        operations = SupplementalOperationRepository(session, user)
        assert operations.start(workflow, batch.operation_id) is None
        assert operations.mark_ambiguous(workflow, batch.operation_id) == "reconciling"
        request = RequestRepository(session, user).request(workflow, lock=True)
        request.graph_snapshot = request.graph_snapshot | {"interaction": {"input_revision": 1}}
    result = SupplementalSearchResult(operation_id=batch.operation_id, input_revision=batch.input_revision,
                                      pool_artifact_id=batch.pool_artifact_id, candidates=[],
                                      outcomes=[{"target_id": "meal", "status": "NO_MATCH"}], usage=capability)

    def unexpected_activation(*_):
        pytest.fail("late result changed the effective pool")

    with workflow_db.sessions.begin() as session:
        assert SupplementalOperationRepository(session, user).finish(
            workflow, result, activate=unexpected_activation) == "stale"
    with workflow_db.sessions.begin() as session:
        assert SupplementalOperationRepository(session, user).finish(
            workflow, result, activate=unexpected_activation) == "stale"
        assert RequestRepository(session, user).request(workflow).graph_snapshot["interaction"]["input_revision"] == 1


@pytest.mark.postgres
def test_reservation_restart_retry_and_result_savepoint(workflow_db, batch_payload):
    user, workflow, batch = prepare_operation(workflow_db, batch_payload)
    capability = SearchUsage(catalog_queries=1)
    limits = SearchLimits(new_candidates_per_batch=2)
    with workflow_db.sessions() as session:
        operations = SupplementalOperationRepository(session, user)
        assert operations.claim(batch, limits, capability=capability)[1]
        session.rollback()
    with workflow_db.sessions.begin() as session:
        operations = SupplementalOperationRepository(session, user)
        assert operations.claim(batch, limits, capability=capability)[1]
    with workflow_db.sessions() as session:
        assert SupplementalOperationRepository(session, user).start(workflow, batch.operation_id) == batch
        session.rollback()
    with workflow_db.sessions.begin() as session:
        operations = SupplementalOperationRepository(session, user)
        assert operations.start(workflow, batch.operation_id) == batch
        assert operations.mark_ambiguous(workflow, batch.operation_id, known_not_sent=True) == "reserved"
    with workflow_db.sessions.begin() as session:
        operations = SupplementalOperationRepository(session, user)
        assert operations.start(workflow, batch.operation_id) == batch
        assert operations.mark_ambiguous(workflow, batch.operation_id, known_not_sent=True) == "reconciling"
    result = SupplementalSearchResult(operation_id=batch.operation_id, input_revision=batch.input_revision,
                                      pool_artifact_id=batch.pool_artifact_id, candidates=[],
                                      outcomes=[{"target_id": "meal", "status": "NO_MATCH"}], usage=capability)

    def failed_save(*_):
        raise RuntimeError("checkpoint write interrupted")

    with workflow_db.sessions.begin() as session:
        operations = SupplementalOperationRepository(session, user)
        with pytest.raises(RuntimeError, match="interrupted"):
            operations.finish(workflow, result, activate=failed_save)
        assert session.get(SupplementalOperationRecord, batch.operation_id).result is None
    activations = []
    with workflow_db.sessions.begin() as session:
        operations = SupplementalOperationRepository(session, user)
        status = operations.finish(workflow, result, activate=lambda _, delta: activations.append(delta))
        assert status == "committed"
    with workflow_db.sessions.begin() as session:
        assert SupplementalOperationRepository(session, user).finish(
            workflow, result, activate=failed_save) == "committed"
    assert activations == [result]


@pytest.mark.postgres
def test_graph_persists_pool_and_handoff_after_outbound_without_workflow_lock(workflow_db, graph_data):
    user, trip_id, workflow = seed(workflow_db)
    components, budget = graph_data
    before = budget.evaluate.side_effect

    async def with_demand(data):
        evaluation = await before(data)
        if len(data.places) == 2:
            evaluation = evaluation.model_validate(evaluation.model_dump() | {"diagnostics": [{
                "code": "MISSING_CANDIDATES", "severity": "BLOCKER", "required": True,
                "group": "FOOD", "role": "lunch", "missing_slots": 1,
            }]})
        return evaluation

    async def find_more(batch):
        from sqlalchemy import text

        with workflow_db.sessions.begin() as other:
            other.execute(text("SET LOCAL lock_timeout = '250ms'"))
            assert RequestRepository(other, user).request(workflow, lock=True).graph_snapshot[
                "interaction"]["pending_search"]["operation_id"] == str(batch.operation_id)
        return SupplementalSearchResult(
            operation_id=batch.operation_id, input_revision=batch.input_revision, pool_artifact_id=batch.pool_artifact_id,
            candidates=[candidate("added")], usage={"catalog_queries": 1},
            outcomes=[{"target_id": batch.targets[0].target_id, "status": "FOUND", "place_ids": ["added"]}],
        )

    budget.evaluate.side_effect = with_demand
    components.place_agent.supplemental_capabilities = lambda: {(SearchPurpose.COVERAGE, "lunch")}
    components.place_agent.search_supplemental = AsyncMock(side_effect=find_more)
    with workflow_db.sessions() as session:
        graph = build(graph_data, interactions_enabled=True, require_destination_timezone=True,
                      persistence=WorkflowPersistence(session, user))
        turn = asyncio.run(graph.run_turn(TripRequest.model_validate(fixture("trip_request")),
                                          current_date=date(2026, 11, 4), trip_id=trip_id, request_id=workflow))
        assert not turn.run.errors
        session.commit()
    with workflow_db.sessions() as session:
        run = WorkflowPersistence(session, user).load_graph(workflow)
        receipt = session.scalar(select(SupplementalOperationRecord).where(
            SupplementalOperationRecord.request_id == workflow))
        assert receipt.status == "committed"
        assert receipt.result["usage"]["catalog_queries"] == 1
        repo = ArtifactRepository(session, user)
        pool = repo.get(run.state.artifacts.candidates_id).payload
        initial_pool = repo.get(receipt.pool_artifact_id).payload
        assert len(pool["places"]) == 3 and len(initial_pool["places"]) == 2
        assert run.outputs["planning_input_builder"].lineage.refs.candidates_id == run.state.artifacts.candidates_id
        assert run.outputs["planning_input_builder"].schema_version == "1.1"
    components.planning_engine.plan.assert_not_called()
    assert budget.evaluate.await_count == 2


@pytest.mark.postgres
@pytest.mark.parametrize('after_interrupt', ['resume', 'delete'])
def test_chat_resumes_or_deletes_interrupted_supplement(workflow_db, graph_data, monkeypatch, after_interrupt):
    from fastapi.testclient import TestClient

    from app.api.auth import get_current_user_id
    from app.db.models import ConversationTurnRecord
    from app.db.session import get_session
    from app.main import create_app
    from app.services.conversations import ConversationWorkflowPersistence
    from app.services.workflow_factory import get_graph_orchestrator

    user, _, _ = seed(workflow_db)
    components, budget = graph_data
    evaluate = budget.evaluate.side_effect
    resume_search = ConversationWorkflowPersistence.resume_supplemental_search
    dispatch_attempts = []

    def count_dispatch(self, batch):
        dispatch_attempts.append(batch.operation_id)
        return resume_search(self, batch)

    monkeypatch.setattr(ConversationWorkflowPersistence, "resume_supplemental_search", count_dispatch)

    async def missing_lunch(data):
        result = await evaluate(data)
        if len(data.places) == 2:
            result = result.model_validate(result.model_dump() | {"diagnostics": [{
                "code": "MISSING_CANDIDATES", "severity": "BLOCKER", "required": True,
                "group": "FOOD", "role": "lunch", "missing_slots": 1,
            }]})
        return result

    async def search(batch):
        with workflow_db.sessions() as session:
            active = session.get(ConversationTurnRecord, identifier)
            assert active.response_payload is None
            chat_url = f'/api/v1/chat/conversations/{active.conversation_id}'
            trip_id = WorkflowPersistence(session, user).request(active.request_id).trip_id
        removing = await asyncio.wait_for(asyncio.to_thread(client.delete, f'/api/v1/trips/{trip_id}'), timeout=10)
        assert removing.status_code == 409, removing.text
        deleting = await asyncio.wait_for(asyncio.to_thread(client.delete, chat_url), timeout=10)
        assert deleting.status_code == 409, deleting.text
        retry = await asyncio.wait_for(asyncio.to_thread(client.post, route, json=body), timeout=10)
        assert retry.status_code == 409, retry.text
        return SupplementalSearchResult(
            operation_id=batch.operation_id, input_revision=batch.input_revision, pool_artifact_id=batch.pool_artifact_id,
            candidates=[candidate("added")], usage={"catalog_queries": 1},
            outcomes=[{"target_id": batch.targets[0].target_id, "status": "FOUND", "place_ids": ["added"]}],
        )

    async def parse_request(*args, **kwargs):
        if 'conversation_id' in body:
            chat_url = f"/api/v1/chat/conversations/{body['conversation_id']}"
            deleting = await asyncio.wait_for(asyncio.to_thread(client.delete, chat_url), timeout=10)
            assert deleting.status_code == 409, deleting.text
        return TripRequest.model_validate(fixture("trip_request"))

    budget.evaluate.side_effect = missing_lunch
    components.place_agent.supplemental_capabilities = lambda: {(SearchPurpose.COVERAGE, "lunch")}
    components.place_agent.search_supplemental = AsyncMock(side_effect=search)
    parse = AsyncMock(side_effect=parse_request)
    script_trip_decisions(monkeypatch, parse)
    app = create_app(Settings(_env_file=None, database_url=None))
    app.dependency_overrides[get_current_user_id] = lambda: user
    app.dependency_overrides[get_session] = workflow_db.session
    app.dependency_overrides[get_graph_orchestrator] = lambda: build(graph_data, interactions_enabled=True)
    identifier = uuid4()
    body = {"input_id": str(identifier), "content": "Travel itinerary"}
    finish = ConversationWorkflowPersistence.finish_supplemental_search

    def crash_after_pool(*args):
        finish(*args)
        raise RuntimeError("crash after committing the pool")

    with TestClient(app, raise_server_exceptions=False) as client:
        route = "/api/v1/chat/messages"
        if after_interrupt == 'delete':
            created = client.post('/api/v1/chat/conversations')
            assert created.status_code == 201, created.text
            body['conversation_id'] = created.json()['conversation_id']
        with monkeypatch.context() as fault:
            fault.setattr(ConversationWorkflowPersistence, "finish_supplemental_search", crash_after_pool)
            assert client.post(route, json=body).status_code == 500
        with workflow_db.sessions() as session:
            turn = session.get(ConversationTurnRecord, identifier)
            assert turn.response_payload is None
            conversation_id = turn.conversation_id
            workflow_id = turn.request_id
            run = WorkflowPersistence(session, user).load_graph(turn.request_id)
            assert {place.place_id for place in run.outputs["place_agent"]} == {"required", "optional", "added"}
            assert "budget_module" not in run.outputs
            candidates_id = run.state.artifacts.candidates_id
        if after_interrupt == 'delete':
            chat_url = f'/api/v1/chat/conversations/{conversation_id}'
            deleted = client.delete(chat_url)
            assert deleted.status_code == 204, deleted.text
            assert client.get(chat_url).status_code == 404
            with workflow_db.sessions() as session:
                assert session.get(ConversationTurnRecord, identifier) is None
                run = WorkflowPersistence(session, user).load_graph(workflow_id)
                assert run.state.artifacts.candidates_id == candidates_id
            parse.assert_awaited_once()
            components.place_agent.search_supplemental.assert_awaited_once()
            return
        resumed = client.post(route, json=body)
        assert resumed.status_code == 201, resumed.text
        assert client.post(route, json=body).json() == resumed.json()
        with workflow_db.sessions() as session:
            run = WorkflowPersistence(session, user).load_graph(UUID(resumed.json()["workflow_id"]))
            assert run.outputs["planning_input_builder"].lineage.refs.candidates_id == candidates_id
        from test_planning_api import route_data
        solve = client.post(f"/api/v1/requests/{workflow_id}/solve",
                            json=route_data(str(run.state.artifacts.planning_input_id)))
        assert solve.status_code == 409 and 'chat conversation' in solve.text
    parse.assert_awaited_once()
    components.place_agent.search_supplemental.assert_awaited_once()
    assert len(dispatch_attempts) == 1
    assert budget.evaluate.await_count == 2
    components.planning_engine.plan.assert_not_called()


@pytest.mark.postgres
def test_guest_cannot_delete_while_chat_turn_is_running(workflow_db, monkeypatch):
    from fastapi.testclient import TestClient

    from ai.workflows.turns import TurnResult
    from app.db.session import get_session
    from app.main import create_app

    app = create_app(Settings(_env_file=None, database_url=None))
    app.dependency_overrides[get_session] = workflow_db.session
    from app.services.workflow_factory import get_graph_orchestrator
    from ai.interface import build_orchestrator
    app.dependency_overrides[get_graph_orchestrator] = lambda: build_orchestrator(app.state.settings)

    async def turn(*args, **kwargs):
        deleting = await asyncio.wait_for(asyncio.to_thread(client.delete, chat_url, headers=headers), timeout=10)
        assert deleting.status_code == 409, deleting.text
        return TurnResult(None, 'Đã xử lý')

    monkeypatch.setattr('app.api.chat.run_turn', turn)
    with TestClient(app) as client:
        guest = client.post('/api/v1/chat/anonymous-sessions')
        assert guest.status_code == 201, guest.text
        headers = {'X-Anonymous-Session-ID': guest.json()['anonymous_session_id']}
        created = client.post('/api/v1/chat/conversations', headers=headers)
        assert created.status_code == 201, created.text
        conversation_id = created.json()['conversation_id']
        chat_url = f'/api/v1/chat/conversations/{conversation_id}'
        sent = client.post('/api/v1/chat/messages', headers=headers,
                           json={'conversation_id': conversation_id, 'content': 'Đi Đà Lạt'})
        assert sent.status_code == 201, sent.text
        assert client.delete(chat_url, headers=headers).status_code == 204


@pytest.mark.postgres
def test_upstream_failure_persists_terminal_snapshot_from_an_existing_checkpoint(workflow_db, graph_data):
    user, trip_id, workflow = seed(workflow_db)
    request = TripRequest.model_validate(fixture("trip_request"))
    today = date(2026, 11, 4)
    with workflow_db.sessions.begin() as session:
        graph = build(graph_data, interactions_enabled=True, stop_after="constraint_planner",
                      persistence=WorkflowPersistence(session, user))
        before = asyncio.run(graph.run_turn(request, current_date=today, trip_id=trip_id, request_id=workflow)).run
        assert before.state.current_step == "constraint_planner"
    components, budget = graph_data
    components.place_agent.find.side_effect = ApplicationError("external_api_error", "Fixture lost catalog")
    with workflow_db.sessions.begin() as session:
        persistence = WorkflowPersistence(session, user)
        previous = persistence.load_graph(workflow)
        graph = build(graph_data, interactions_enabled=True, persistence=persistence)
        failed = asyncio.run(graph.run_turn(previous.outputs["request_parser"], current_date=today,
                                            previous=previous)).run
        assert failed.state.status == "failed"
        assert failed.state.current_step == "place_agent"
        assert failed.interaction.phase == "BLOCKED_UPSTREAM"
        assert failed.errors[-1].message.endswith("Fixture lost catalog")
    with workflow_db.sessions() as session:
        final = WorkflowPersistence(session, user).load_graph(workflow)
        assert final == failed
        assert final.state.destination_episode.status == "failed"
        assert final.state.artifacts.time_constraints_id == before.state.artifacts.time_constraints_id
    budget.evaluate.assert_not_called()
    components.planning_engine.plan.assert_not_called()


@pytest.mark.postgres
def test_http_planning_actions_are_revision_checked_and_idempotent(workflow_db, graph_data, monkeypatch):
    from fastapi.testclient import TestClient

    from app.api.auth import get_current_user_id
    from app.db.session import get_session
    from app.main import create_app
    from app.services.workflow_factory import get_graph_orchestrator

    user, _, _ = seed(workflow_db)
    components, budget = graph_data
    original = budget.evaluate.side_effect

    async def with_conflict(data):
        evaluation = await original(data)
        return evaluation.model_validate(evaluation.model_dump() | {"required_cost": {
            "basis": "GROUP", "budget_vnd": 100, "allowed_vnd": "100", "known_min_vnd": "101",
            "known_max_vnd": "101", "confirmed_min_vnd": "101", "unpriced_place_ids": [],
            "status": "ABOVE_ALLOWED_BUDGET",
        }})

    budget.evaluate.side_effect = with_conflict
    extraction = AsyncMock(return_value=TripRequest.model_validate(fixture("trip_request")))
    script_trip_decisions(monkeypatch, extraction)
    app = create_app(Settings(_env_file=None, database_url=None))
    app.dependency_overrides[get_current_user_id] = lambda: user
    app.dependency_overrides[get_session] = workflow_db.session
    app.dependency_overrides[get_graph_orchestrator] = lambda: build(
        graph_data, interactions_enabled=True, interactions_account_only=True, require_destination_timezone=True)
    with TestClient(app) as client:
        route = "/api/v1/chat/messages"
        first = client.post(route, json={"input_id": str(uuid4()), "content": "Lên kế hoạch"})
        assert first.status_code == 201, first.text
        turn = first.json()
        assert turn["phase"] == "WAITING_USER"
        question, = turn["questions"]
        checkpoint = client.get(f"/api/v1/chat/conversations/{turn['conversation_id']}/checkpoint")
        assert checkpoint.json()["questions"] == turn["questions"]
        body = {
            "input_id": str(uuid4()), "conversation_id": turn["conversation_id"], "content": "Giữ nguyên",
            "workflow_id": turn["workflow_id"], "episode_id": turn["episode_id"], "question_id": question["question_id"],
            "expected_revision": turn["revision"], "expected_input_revision": turn["input_revision"],
            "expected_transitions": turn["transitions"],
            "planning_answer": {"question_id": question["question_id"], "expected_input_revision": turn["input_revision"],
                                "action": {"kind": "decline"}, "option_id": "decline"},
        }
        stale = body | {"planning_answer": body["planning_answer"] | {"expected_input_revision": 9}}
        assert client.post(route, json=stale).status_code == 409
        response = client.post(route, json=body)
        assert response.status_code == 201, response.text
        assert response.json()["phase"] == "HANDOFF_BLOCKED"
        assert client.post(route, json=body).json() == response.json()
        assert client.post(route, json=body | {"content": "Edited duplicate"}).status_code == 409
        handoff = client.get(f"/api/v1/requests/{turn['workflow_id']}/planning-handoff")
        assert handoff.status_code == 200, handoff.text
        assert handoff.json()["readiness"] == "USER_ACTION_REQUIRED"

        after_decline = response.json()
        proposed = TripRequest.model_validate(fixture("trip_request"))
        proposed.budget.amount += 10_000
        extraction.return_value = proposed
        edits = [{
            "input_id": str(uuid4()), "conversation_id": turn["conversation_id"], "content": "Raise the cap",
            "workflow_id": turn["workflow_id"], "expected_revision": after_decline["revision"],
            "expected_input_revision": after_decline["input_revision"],
            "expected_transitions": after_decline["transitions"],
        } for _ in range(2)]
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(lambda edit: client.post(route, json=edit), edits))
        assert sorted(item.status_code for item in responses) == [201, 409]
        winner, = [item.json() for item in responses if item.status_code == 201]
        current = client.get(f"/api/v1/chat/conversations/{turn['conversation_id']}/checkpoint").json()
        assert current["revision"] == winner["revision"] == after_decline["revision"] + 1
        assert current["input_revision"] == after_decline["input_revision"] + 1
    assert extraction.await_count == budget.evaluate.await_count == 2
    components.planning_engine.plan.assert_not_called()


@pytest.mark.postgres
@pytest.mark.parametrize("first_turn", [
    "normal", "timeout", "scope_confirmation", "transport_revision",
    pytest.param("live", marks=[
        pytest.mark.live,
        pytest.mark.skipif(os.getenv("TR06_LIVE_SMOKE") != "1", reason="Opt in with TR06_LIVE_SMOKE=1"),
    ]),
])
def test_chat_real_solver_roundtrips_hotel_evidence_and_name(workflow_db, dataset, snapshot, monkeypatch, first_turn):
    from datetime import date
    from fastapi.testclient import TestClient
    from ortools.sat.python import cp_model

    from ai.workflows.planning.graph_workflow import LangGraphOrchestrator
    from ai.workflows.planning.mock_workflow import mock_components
    from app.api.auth import get_current_user_id
    from app.db.session import get_session
    from app.main import create_app
    from app.services.workflow_factory import get_graph_orchestrator

    data, agent = hotel_fixture(dataset, snapshot, rooms=[2, 1])
    hotel, = data.places
    trip = data.request
    if first_turn in {"scope_confirmation", "live"}:
        trip.budget.includes.append("local_transport")
    trip.trip.lodging_nights = 2
    trip.daily_preferences = []
    trip.preferences.interests = ["museum"]
    trip.meta.field_sources["preferences.interests"] = "inferred"
    trip.meta.field_confidences["preferences.interests"] = 1.0
    prompt = "Lên lịch và đặt kế hoạch lưu trú."
    settings = Settings(_env_file=None, database_url=None)
    if first_turn == "live":
        settings = Settings(database_url=None, llm_provider="openai", place_recommendation_enabled=False)
        start = date.today() + timedelta(days=30)
        end = start + timedelta(days=2)
        prompt = (
            f"Lập lịch du lịch Đà Lạt, Lâm Đồng, Việt Nam từ {start:%d/%m/%Y} tới {end:%d/%m/%Y}. "
            "Đoàn 3 người lớn, không có trẻ em. Cần ở khách sạn 2 đêm, chia 2 phòng, một phòng 2 người "
            "và một phòng 1 người. Ngân sách cứng tổng đoàn 4.500.000 VND cho lưu trú và di chuyển. "
            "Bắt buộc đi xe máy, nhịp thư thả, không có sở thích tham quan cụ thể, giờ hoạt động từ 08:00 tới 18:00, "
            "không có điểm tham quan bắt buộc. Múi giờ Asia/Ho_Chi_Minh."
        )
        agent.settings = settings
        agent.llm = None
    else:
        extraction = AsyncMock(return_value=trip)
        script_trip_decisions(monkeypatch, extraction)
    components = mock_components()
    components.place_agent.find = AsyncMock(return_value=[hotel])
    defaults = fixture("planner_defaults") | {"meal_windows": [], "rest_minutes": 0}
    user, _, _ = seed(workflow_db)
    app = create_app(settings)
    app.dependency_overrides[get_current_user_id] = lambda: user
    app.dependency_overrides[get_session] = workflow_db.session
    app.dependency_overrides[get_graph_orchestrator] = lambda: LangGraphOrchestrator(
        components, budget_agent=agent, defaults=defaults, execute_handoff=True,
        routing_provider_factory=lambda mode: HaversineRoutingMatrix(mode=mode),
    )
    with TestClient(app) as client:
        route = "/api/v1/chat/messages"
        if first_turn == "timeout":
            native_solve = cp_model.CpSolver.solve

            def deadline(solver, *args, **kwargs):
                solver.parameters.max_time_in_seconds = 1e-9
                return native_solve(solver, *args, **kwargs)

            with monkeypatch.context() as patch:
                patch.setattr(cp_model.CpSolver, "solve", deadline)
                response = client.post(route, json={"content": "Lên lịch và đặt kế hoạch lưu trú."})
            assert response.status_code == 201, response.text
            timed_out = response.json()
            assert timed_out["planning_outcome"] == "timeout", timed_out
            assert timed_out["itinerary"] is None
            saved_timeout = client.get(f"/api/v1/requests/{timed_out['workflow_id']}/run").json()
            assert saved_timeout["outputs"]["planning_engine"]["diagnostics"]["native_solver_status"] == "UNKNOWN"
            trip_id = saved_timeout["state"]["trip_id"]
            assert client.get(f"/api/v1/trips/{trip_id}/itinerary").status_code == 404
            response = client.post(route, json={
                "conversation_id": timed_out["conversation_id"], "workflow_id": timed_out["workflow_id"],
                "expected_revision": timed_out["revision"], "expected_transitions": timed_out["transitions"],
                "content": "Lập lại lịch trình với yêu cầu cũ.",
            })
        else:
            response = client.post(route, json={"content": prompt})
        if first_turn in {"scope_confirmation", "live"}:
            assert response.status_code == 201, response.text
            pending = response.json()
            assert pending["workflow_status"] == "clarifying"
            assert pending["itinerary"] is None
            question, = pending["questions"]
            assert set(question["constraint_proposal"]["current_values"]["budget.includes"]) == {
                "accommodation", "local_transport"}
            response = client.post(route, json={
                "conversation_id": pending["conversation_id"], "workflow_id": pending["workflow_id"],
                "expected_revision": pending["revision"], "expected_transitions": pending["transitions"],
                "episode_id": question["episode_id"], "question_id": question["question_id"], "content": "Có",
            })
        assert response.status_code == 201, response.text
        turn = response.json()
        if first_turn == "live" and turn["planning_outcome"] != "completed":
            from ai.workflows.planning.planning_handoff import PlanningHandoff
            from ai.planning.configuration import default_optimization, default_solver_config, default_weights
            from ai.planning.handoff_adapter import build_planning_input
            from shared.errors import ApplicationError

            checkpoint = client.get(f"/api/v1/requests/{turn['workflow_id']}/run").json()
            handoff = checkpoint.get("outputs", {}).get("planning_input_builder", {})
            request = checkpoint.get("outputs", {}).get("request_parser", {})
            adapter_error = None
            if handoff:
                try:
                    build_planning_input(PlanningHandoff.model_validate(handoff), weights=default_weights(),
                        optimization=default_optimization(), solver_config=default_solver_config())
                except ApplicationError as error:
                    adapter_error = (error.code, error.message)
            pytest.fail(str({
                "planning_outcome": turn["planning_outcome"], "questions": turn["questions"],
                "blockers": handoff.get("blockers"), "conflicts": handoff.get("conflicts"),
                "budget": request.get("budget"), "trip": request.get("trip"),
                "preferences": request.get("preferences"), "adapter_error": adapter_error,
                "warnings": handoff.get("budget_evaluation", {}).get("trip_budget", {}).get("warnings"),
                "attempts": handoff.get("budget_evaluation", {}).get("llm_attempts"),
            }))
        assert turn["planning_outcome"] == "completed", {
            field: turn[field] for field in (
                "planning_outcome", "workflow_status", "error_code", "missing_fields", "assistant", "questions",
            )
        }
        itinerary = turn["itinerary"]
        assert itinerary["selected_hotel_id"] == hotel.place_id
        assert itinerary["summary"]["total_cost"] == {"min": 1_200_000, "max": 1_200_000}
        assert itinerary["budget_cost_categories"] == ["accommodation"]
        assert "chưa bao gồm chi phí di chuyển" in turn["assistant"]["content"]
        workflow_id = turn["workflow_id"]
        with workflow_db.sessions.begin() as session:
            session.execute(update(PlaceRecord).where(PlaceRecord.place_id == hotel.place_id)
                            .values(name="Renamed hotel in the catalog", price={
                                "min": 99_000, "max": 99_000, "currency": "VND", "price_status": "ESTIMATED",
                            }))
        persisted = client.get(f"/api/v1/trips/{itinerary['trip_id']}/itinerary")
        assert persisted.status_code == 200, persisted.text
        assert persisted.json() == {
            "itinerary": itinerary, "place_names": {hotel.place_id: hotel.name},
            "cost_breakdown": {
                "accommodation_nights": 2, "accommodation_price_status": "ESTIMATED",
                "accommodation_total": itinerary["summary"]["total_cost"],
                "daily_flexible_costs": {str(day["day"]): {"min": 0, "max": 0} for day in itinerary["days"]},
            },
        }
        result = client.get(f"/api/v1/requests/{workflow_id}/run")
        assert result.status_code == 200, result.text
        saved = result.json()
        outputs = saved["outputs"]
        if first_turn == "live":
            attempts = outputs["budget_module"]["llm_attempts"]
            assert any(attempt["task"] == "budget_preferences" and attempt["output_accepted"] is True
                       for attempt in attempts), attempts
            assert saved["solver_input"]["travel_time_matrix"]["mode"] == "motorbike"
        assert outputs["request_parser"]["trip"]["room_requirement"]["occupancies"] == [2, 1]
        assert outputs["planning_input_builder"]["lodging"]["options"][0]["room_occupancies"] == [2, 1]
        rate = saved["solver_input"]["hotel_candidates"][0]["room_rate"]
        assert saved["solver_input"]["travel_cost_per_km"] is None
        assert rate["room_occupancies"] == [2, 1]
        assert rate["source_urls"]
        assert outputs["validator"]["is_valid"]
        assert saved["final_result"] == itinerary
        price = itinerary["price_snapshots"][hotel.place_id]
        assert price["evidence"]["published_price"]["snapshot_as_of"]
        assert price["booking_cost"] == {"min": 600_000, "max": 600_000}
        assert price["evaluation_artifact_id"] == saved["state"]["artifacts"]["costed_candidates_id"]
        if first_turn == "transport_revision":
            updated = trip.model_copy(deep=True)
            updated.preferences.transport_modes = ["public_transport"]
            extraction.return_value = updated
            revised = client.post(route, json={
                "conversation_id": turn["conversation_id"], "workflow_id": workflow_id,
                "expected_revision": turn["revision"], "expected_transitions": turn["transitions"],
                "content": "Đổi sang xe buýt.",
            })
            assert revised.status_code == 201, revised.text
            result = revised.json()
            assert result["planning_outcome"] == "completed", result
            assert not result["questions"]
            assert result["itinerary"]["routing_estimate"]["mode"] == "public_transport"
            assert "Chưa xác minh tuyến" in result["assistant"]["content"]
            assert result["itinerary"]["summary"]["total_cost"] == itinerary["summary"]["total_cost"]
            active = client.get(f"/api/v1/requests/{workflow_id}/run").json()
            assert active["solver_input"]["travel_time_matrix"]["provenance"]["auxiliary_minutes"] == 15
            for field in ("time_constraints_id", "planning_input_id", "itinerary_id"):
                assert active["state"]["artifacts"][field] != saved["state"]["artifacts"][field]
            assert active["outputs"]["validator"]["is_valid"]


@pytest.mark.postgres
def test_supplemental_catalog_read_prioritizes_price_and_leaves_catalog_intact(workflow_db):
    import json
    from sqlalchemy import text
    from app.repositories.place_catalog import PlaceCatalog

    with workflow_db.engine.begin() as connection:
        connection.execute(text("""
            INSERT INTO places(place_id, name, area_id, primary_taxonomy, taxonomy_tags,
                               latitude, longitude, rating, price)
            VALUES ('catalog-price-known','Published price','hue','local_food',ARRAY['local_food'],
                    16.4,107.5,4.1,CAST(:price AS jsonb)),
                   ('catalog-price-unknown','No quote','hue','local_food',ARRAY['local_food'],
                    16.4,107.5,4.9,NULL)
        """), {"price": json.dumps({
            "min": 15_000, "max": 30_000, "currency": "VND", "price_status": "ESTIMATED",
            "agent_c_budget": {"default_rate": {
                "price_status": "VERIFIED_PRICE", "min_vnd": 15_000, "max_vnd": 30_000, "unit": "VND_PER_PERSON_MEAL",
            }},
        })})
    query = text("SELECT place_id, price FROM places WHERE place_id LIKE 'catalog-price-%' ORDER BY place_id")
    with workflow_db.engine.connect() as connection:
        before = connection.execute(query).all()
    catalog = PlaceCatalog(workflow_db.engine)
    rows = asyncio.run(catalog.fetch_supplemental_candidates(
        "Huế", "Asia/Ho_Chi_Minh", "local_food", limit=2, excluded=set(), banned_types=set(), min_rating=3,
        prefer_price=True, reference_vnd=35_000, comparison_unit="VND_PER_PERSON_MEAL",
    ))
    assert [(row.place_id, row.price_record_present) for row in rows] == [
        ("catalog-price-known", True), ("catalog-price-unknown", False),
    ]
    with workflow_db.engine.connect() as connection:
        assert connection.execute(query).all() == before


@pytest.mark.postgres
def test_discovery_filters_catalog_by_city_and_current_location(workflow_db):
    from fastapi.testclient import TestClient
    from sqlalchemy import text
    from app.db.session import get_session
    from app.main import create_app

    with workflow_db.engine.begin() as connection:
        connection.execute(text("""
            INSERT INTO places(place_id, name, area_id, primary_taxonomy, taxonomy_tags,
                               category, types, latitude, longitude, rating, business_status)
            VALUES ('discover-nha-trang', 'Nha Trang discovery fixture', 'nha_trang', 'beach',
                    ARRAY['beach'], 'beach', ARRAY['beach'], 12.24, 109.196, 4.8, 'OPERATIONAL'),
                   ('discover-da-lat', 'Da Lat discovery fixture', 'da_lat', 'nature_scenery',
                    ARRAY['nature_scenery'], 'nature_scenery', ARRAY['park'], 11.94, 108.44, 4.9, 'OPERATIONAL'),
                   ('discover-closed', 'Closed Nha Trang fixture', 'nha_trang', 'beach',
                    ARRAY['beach'], 'beach', ARRAY['beach'], 12.241, 109.196, 5.0, 'CLOSED_PERMANENTLY'),
                   ('discover-mock', 'Mock Nha Trang fixture', 'nha_trang', 'beach',
                    ARRAY['beach'], 'beach', ARRAY['beach'], 12.241, 109.196, 5.0, 'OPERATIONAL')
        """))
        connection.execute(text("UPDATE places SET source = 'mock' WHERE place_id = 'discover-mock'"))
        connection.execute(text("""
            UPDATE places SET photos = '[{"url":"https://example.test/beach.jpg"}]'::jsonb
            WHERE place_id = 'discover-nha-trang'
        """))
    app = create_app(Settings(_env_file=None, database_url=None))
    app.dependency_overrides[get_session] = workflow_db.session
    with TestClient(app) as client:
        path = '/api/v1/places/discover'
        response = client.get(path, params={'city': 'Nha Trang, Khánh Hòa', 'limit': 20})
        assert response.status_code == 200, response.text
        assert response.json()['city'] == 'Nha Trang'
        fixtures = [place for place in response.json()['places'] if place['id'].startswith('discover-')]
        assert [place['id'] for place in fixtures] == ['discover-nha-trang']
        details = client.get(f"/api/v1/places/{fixtures[0]['id']}")
        assert details.status_code == 200, details.text
        assert fixtures[0]['photos'] == details.json()['photos'] == [{'url': 'https://example.test/beach.jpg'}]
        response = client.get(path, params={'latitude': 11.941, 'longitude': 108.44, 'limit': 20})
        assert response.status_code == 200, response.text
        fixtures = [place for place in response.json()['places'] if place['id'].startswith('discover-')]
        assert {place['id'] for place in fixtures} == {'discover-da-lat'}
        assert fixtures[0]['distance_km'] < 1
        assert fixtures[0]['photos'] is None
        assert client.get(path, params={'city': 'Unsupported city'}).json()['places'] == []
        assert client.get(path).status_code == 422


@pytest.mark.postgres
def test_canonical_vector_catalog_orders_within_scope_and_keeps_duplicate_names(workflow_db):
    from sqlalchemy import text
    from app.repositories.place_catalog import PlaceCatalog

    closest = [1.0, 0.0, *([0.0] * 1022)]
    farther = [0.0, 1.0, *([0.0] * 1022)]
    with workflow_db.engine.begin() as connection:
        connection.execute(text("""
            INSERT INTO places(place_id, google_place_id, name, area_id, primary_taxonomy, taxonomy_tags,
                               latitude, longitude, rating, embedding, embedding_model)
            VALUES ('vector-fixture-near', 'near-alias', 'Twin Museum', 'hue', 'museum', ARRAY['museum'],
                    16.4, 107.5, 4.0, CAST(:closest AS vector), 'fixture-embedding'),
                   ('vector-fixture-far', NULL, 'Twin Museum', 'hue', 'museum', ARRAY['museum'],
                    16.4, 107.5, 4.9, CAST(:farther AS vector), 'fixture-embedding'),
                   ('vector-fixture-outside', NULL, 'Twin Museum', 'ha_noi', 'museum', ARRAY['museum'],
                    21.0, 105.8, 5.0, CAST(:closest AS vector), 'fixture-embedding')
        """), {"closest": str(closest), "farther": str(farther)})
    catalog = PlaceCatalog(workflow_db.engine)

    async def read():
        has_places, schema = await catalog.embedding_status("Huế", "fixture-embedding")
        assert has_places and schema in {"public", "extensions"}
        ranked = await catalog.fetch_candidates_by_taxonomy(
            "Huế", "Asia/Ho_Chi_Minh", "museum", limit=2, excluded=set(), banned_types=set(), min_rating=3,
            embedding=closest, embedding_model="fixture-embedding", vector_schema=schema,
        )
        matches = await catalog.fetch_references("Huế", "Asia/Ho_Chi_Minh", ["Twin Museum"])
        alias = await catalog.fetch_references("Huế", "Asia/Ho_Chi_Minh", ["near-alias"])
        assert [place.place_id for place in ranked] == ["vector-fixture-near", "vector-fixture-far"]
        assert {place.place_id for place in matches} == {"vector-fixture-near", "vector-fixture-far"}
        assert [place.place_id for place in alias] == ["vector-fixture-near"]

    asyncio.run(read())


@pytest.mark.postgres
def test_account_chat_solves_saves_and_replans_hotel_itinerary(workflow_db, monkeypatch):
    import json
    from fastapi.testclient import TestClient
    from sqlalchemy import text

    from ai.agents.budget.agent import BudgetAgent
    from ai.agents.budget.prices import load_metadata
    from ai.agents.llm import MockLLMAdapter
    from ai.agents.recommendation.agent import GoogleRecommendationAgent
    from ai.agents.recommendation.contracts import QueryGroup
    from ai.workflows.planning.graph_workflow import LangGraphOrchestrator
    from ai.workflows.planning.mock_workflow import mock_components
    from ai.planning import engine
    from app.api.auth import get_current_user_id
    from app.db.session import get_session
    from app.main import create_app
    from app.repositories.budget_catalog import BudgetCatalog
    from app.services.workflow_factory import get_graph_orchestrator
    from scripts.import_hotels import validate_dataset
    from shared.contracts import TimeConstraints
    from test_budget_prices import METADATA

    user, _, _ = seed(workflow_db)
    bundle = validate_dataset()
    hotel = next(row for row in bundle.places.values() if row["area_id"] == "da_lat")
    hotel_id = hotel["place_id"]
    with workflow_db.engine.begin() as connection:
        connection.execute(text("""
            INSERT INTO places(place_id, name, area_id, primary_taxonomy, taxonomy_tags, category, types,
                business_status, latitude, longitude, rating, user_rating_count, price, description)
            VALUES (:place_id, :name, :area_id, 'hotel', ARRAY['hotel'], 'hotel', ARRAY['hotel','lodging'],
                'OPERATIONAL', :latitude, :longitude, :rating, :user_rating_count, CAST(:price AS jsonb), :description)
        """), hotel | {"price": json.dumps(hotel["price"])})
    request = TripRequest.model_validate(fixture("trip_request"))
    request.trip.lodging_required = True
    request.destination.must_visit = [hotel_id]
    request.budget.includes = ["accommodation"]
    request.budget.amount = 9_000_000
    request.travelers.adults, request.travelers.children = 3, 0
    decisions = AsyncMock(return_value=request)
    script_trip_decisions(monkeypatch, decisions)
    monkeypatch.setattr("ai.agents.recommendation.agent.structured", AsyncMock(return_value=[
        QueryGroup(taxonomy="local_food", priority=.5, origin="default", evidence_priorities=[.5],
                   queries=["Quán ăn Đà Lạt"]),
        QueryGroup(taxonomy="museum", priority=.5, origin="inferred", evidence_priorities=[.5],
                   queries=["Bảo tàng Đà Lạt"]),
    ]))
    settings = Settings(_env_file=None, database_url=None, llm_provider="openai",
                        openai_api_key="fixture", openai_model="fixture")
    catalog = BudgetCatalog(workflow_db.engine)
    metadata = load_metadata(METADATA, "2026-12-11-v1")
    components = mock_components()
    components.place_agent = GoogleRecommendationAgent(settings, catalog=catalog)
    components.planning_engine.plan = AsyncMock(side_effect=AssertionError("Engine call before matrix handoff"))
    windows = fixture("time_constraints")
    for day in windows["days"]:
        day["meal_windows"] = []
        day["preferences"] = []
        day["target_activity_count"]["min"] = {"value": 0, "is_hard": False}
        day["rest_minutes"] = {"value": 0, "is_hard": False}
        day["start_location_id"] = day["end_location_id"] = None
    components.constraint_planner.build = AsyncMock(return_value=TimeConstraints.model_validate(windows))
    # Count planning attempts. One attempt may run several native CP-SAT phases
    # (main search, then the exact budget phase).
    solves = []
    engine_solve = engine.CPSATPlanningEngine.solve

    def count_solve(planning_engine, *args, **kwargs):
        solves.append(planning_engine)
        return engine_solve(planning_engine, *args, **kwargs)

    monkeypatch.setattr(engine.CPSATPlanningEngine, "solve", count_solve)
    budget = BudgetAgent(settings, catalog, metadata, llm=MockLLMAdapter([TimeoutError()] * 12))
    app = create_app(Settings(_env_file=None, database_url=None))
    app.dependency_overrides[get_current_user_id] = lambda: user
    app.dependency_overrides[get_session] = workflow_db.session
    app.dependency_overrides[get_graph_orchestrator] = lambda: LangGraphOrchestrator(
        components, budget_agent=budget, interactions_enabled=True, interactions_account_only=True,
        require_destination_timezone=True, defaults=fixture("planner_defaults"), execute_handoff=True,
        routing_provider_factory=lambda mode: HaversineRoutingMatrix(mode=mode),
    )

    with TestClient(app, raise_server_exceptions=False) as client:
        route = "/api/v1/chat/messages"

        empty_chat = client.post("/api/v1/chat/conversations")
        assert empty_chat.status_code == 201
        assert client.get("/api/v1/chat/conversations").json()[0]["conversation_id"] == empty_chat.json()["conversation_id"]
        assert client.delete(f"/api/v1/chat/conversations/{empty_chat.json()['conversation_id']}").status_code == 204

        first_body = {"input_id": str(uuid4()), "content": "Tìm khách sạn Đà Lạt"}
        first = client.post(route, json=first_body)
        assert first.status_code == 201, first.text
        turn = first.json()
        response = client.get(f"/api/v1/requests/{turn['workflow_id']}/run")
        assert response.status_code == 200, response.text
        assert response.json()["final_result"] == turn["itinerary"]
        # The current policy uses two nights for this three-day request.
        assert turn["trip_request"]["trip"].get("lodging_nights") is None
        assert not turn["questions"]
        assert client.post(route, json=first_body).json() == turn
        assert turn["planning_outcome"] == turn["workflow_status"] == "completed", turn
        assert len(solves) == 1
        itinerary = turn["itinerary"]
        assert itinerary["selected_hotel_id"] == hotel_id and itinerary["hotel_nights"] == 2
        from shared.planning_endpoints import VIRTUAL_END, VIRTUAL_START

        assert [(day["start_location_id"], day["end_location_id"]) for day in itinerary["days"]] == [
            (VIRTUAL_START, hotel_id), (hotel_id, hotel_id), (hotel_id, VIRTUAL_END),
        ]
        assert hotel["name"] in turn["assistant"]["content"]
        checkpoint_url = f"/api/v1/chat/conversations/{turn['conversation_id']}/checkpoint"
        result_url = f"/api/v1/requests/{turn['workflow_id']}/result"
        checkpoint = client.get(checkpoint_url).json()
        assert checkpoint["itinerary"] == itinerary
        assert checkpoint["itinerary_preview"] == turn["itinerary_preview"]
        assert checkpoint["itinerary_preview"]["place_names"][hotel_id] == hotel["name"]
        assert client.get(result_url).json() == itinerary
        # Updating the account's long-term preferences must leave an accepted trip intact.
        updated_profile = client.patch('/api/v1/profile', json={'preferences_patch': {
            'wrappingUp': {'activities': ['Shopping'], 'notes': 'A different preference for future trips'}}})
        assert updated_profile.status_code == 200, updated_profile.text
        assert client.get(checkpoint_url).json()["itinerary"] == itinerary
        assert client.get(result_url).json() == itinerary
        assert len(solves) == 1
        response = client.get(f"/api/v1/requests/{turn['workflow_id']}/planning-handoff")
        assert response.status_code == 200, response.text
        handoff = response.json()
        assert handoff["lodging"]["inventory_status"] == "UNCONFIRMED"
        option, = handoff["lodging"]["options"]
        assert option["room_occupancies"] == [2, 1]
        assert option["group_per_night_vnd"] == {bound: hotel["price"][bound] * 2 for bound in ("min", "max")}
        with workflow_db.sessions() as session:
            loaded = WorkflowPersistence(session, user).load_graph(UUID(turn["workflow_id"]))
            assert loaded.outputs["planning_input_builder"].model_dump(mode="json") == handoff
            assert loaded.solver_input.travel_time_matrix.provenance.status == "ESTIMATED"
            assert loaded.outputs["validator"].is_valid
            accepted_id = loaded.state.artifacts.itinerary_id
        trip_url = f"/api/v1/trips/{itinerary['trip_id']}/itinerary"
        accepted_view = client.get(trip_url).json()
        assert accepted_view["itinerary"] == itinerary
        assert accepted_view["place_names"][hotel_id] == hotel["name"]
        detailed_view = client.get(trip_url, params={"include_details": True}).json()
        assert detailed_view["itinerary"] == itinerary
        assert detailed_view["details"]["travelers"] == 3
        assert detailed_view["details"]["place_coordinates"][hotel_id] == [hotel["latitude"], hotel["longitude"]]
        conversations_url = "/api/v1/chat/conversations"
        save_url = f"{conversations_url}/{turn['conversation_id']}/save-trip"
        chat, = client.get(conversations_url).json()
        assert chat["conversation_id"] == turn["conversation_id"]
        assert chat["saved_itinerary_id"] is None
        item_url = f"/api/v1/trips/{itinerary['trip_id']}"
        assert client.patch(item_url, json={"title": "Family holiday"}).status_code == 200
        library = '/api/v1/trips?scope=library'
        assert itinerary['trip_id'] not in {row['trip_id'] for row in client.get(library).json()}
        save_body = {"itinerary_id": str(accepted_id), "expected_revision": turn["revision"]}
        assert client.post(save_url, json=save_body | {"itinerary_id": str(uuid4())}).status_code == 409
        saved = client.post(save_url, json=save_body)
        assert saved.status_code == 200, saved.text
        assert saved.json()["saved_itinerary_id"] == str(accepted_id)
        assert client.post(save_url, json=save_body).json() == saved.json()
        visible = {row['trip_id']: row for row in client.get(library).json()}
        assert visible[itinerary['trip_id']]['title'] == 'Family holiday'
        assert visible[itinerary['trip_id']]['start_date'] == itinerary['days'][0]['date']
        chat, = client.get(conversations_url).json()
        assert chat["trip_id"] == itinerary["trip_id"]
        assert chat["saved_itinerary_id"] == str(accepted_id)
        chat_url = f"{conversations_url}/{turn['conversation_id']}"
        assert client.patch(chat_url, json={"title": "   "}).status_code == 422
        renamed_chat = client.patch(chat_url, json={"title": " Đà Lạt cùng gia đình "})
        assert renamed_chat.status_code == 200, renamed_chat.text
        assert renamed_chat.json()["title"] == "Đà Lạt cùng gia đình"
        assert client.get(conversations_url).json()[0]["title"] == "Đà Lạt cùng gia đình"
        assert client.get(checkpoint_url).json()["revision"] == turn["revision"]
        parsed = loaded.outputs["request_parser"]

        def edit_body(turn, proposed):
            decisions.return_value = proposed
            return {
                "input_id": str(uuid4()),
                "content": "Cập nhật lịch trình", "conversation_id": turn["conversation_id"],
                "workflow_id": turn["workflow_id"], "expected_revision": turn["revision"],
                "expected_input_revision": turn["input_revision"], "expected_transitions": turn["transitions"],
            }

        def edit(turn, proposed):
            response = client.post(route, json=edit_body(turn, proposed))
            assert response.status_code == 201, response.text
            return response.json()

        turn = edit(turn, parsed)
        assert len(solves) == 1 and turn["itinerary"] == itinerary
        assert client.get(result_url).json() == itinerary

        renamed = "RENAMED_CATALOG_HOTEL"
        with workflow_db.engine.begin() as connection:
            connection.execute(text("UPDATE places SET name = :name WHERE place_id = :id"),
                               {"name": renamed, "id": hotel_id})
        extract = engine.extract_itinerary
        monkeypatch.setattr(engine, "extract_itinerary", lambda built, solver, _: extract(built, solver, "UNKNOWN"))
        changed = parsed.model_copy(deep=True)
        changed.budget.amount += 100_000
        from sqlalchemy.exc import OperationalError
        from ai.workflows.planning.graph_workflow import GraphRun
        from app.db.models import WorkflowRequestRecord

        with workflow_db.sessions() as reader:
            persistence = WorkflowPersistence(reader, user)
            # An edit commits between the snapshot read and canonical validation.
            stale = GraphRun.model_validate(persistence.request(UUID(turn["workflow_id"])).graph_snapshot)
            turn = edit(turn, changed)
            with pytest.raises(ApplicationError, match="Snapshot differs from persisted"):
                persistence._validate_canonical(stale, persistence.request(stale.state.request_id))
            current = persistence.load_graph(stale.state.request_id, read_only=True)
            assert current.state.status == turn["workflow_status"]
            with workflow_db.sessions() as writer:
                with pytest.raises(OperationalError) as busy:
                    writer.execute(select(WorkflowRequestRecord).where(
                        WorkflowRequestRecord.request_id == stale.state.request_id).with_for_update(nowait=True))
                assert busy.value.orig.sqlstate == "55P03"
        # A failed edit leaves the accepted request and itinerary active.
        assert turn["planning_outcome"] == "completed" and turn["itinerary"] == itinerary
        assert turn["workflow_status"] == "completed"
        assert turn["trip_request"]["budget"]["amount"] == parsed.budget.amount
        assert client.get(checkpoint_url).json()["itinerary"] == itinerary
        assert client.get(trip_url).json() == accepted_view
        assert client.get(trip_url, params={"include_details": True}).json() == detailed_view
        assert client.get(result_url).json() == itinerary
        with workflow_db.sessions() as session:
            timed_out = WorkflowPersistence(session, user).load_graph(UUID(turn["workflow_id"]))
            assert timed_out.state.artifacts == loaded.state.artifacts and timed_out.edit is None
            assert timed_out.history[-1]["event"] == "edit_rolled_back"
            assert ArtifactRepository(session, user).get(accepted_id).payload == itinerary
            assert [attempt.random_seed for attempt in timed_out.attempts[-3:]] == [42, 43, 44]

        monkeypatch.setattr(engine, "extract_itinerary", extract)
        turn = edit(turn, changed)
        assert turn["planning_outcome"] == "completed"
        assert len(solves) == 5 and client.get(trip_url).status_code == 200
        last_accepted = turn["itinerary"]
        assert turn["saved_itinerary_id"] == str(accepted_id)
        assert client.get(trip_url).json() == accepted_view
        assert client.post(save_url, json=save_body).status_code == 409
        saved = client.post(save_url, json={"itinerary_id": turn["itinerary_id"], "expected_revision": turn["revision"]})
        assert saved.status_code == 200, saved.text
        assert saved.json()["saved_itinerary_id"] == turn["itinerary_id"]
        last_view = client.get(trip_url).json()
        assert last_view["itinerary"] == last_accepted
        assert last_view["place_names"][hotel_id] == hotel["name"]  # Reused handoff retains the candidate's recorded name.

        # Use a catalog place outside this planning pool so the actual Validator
        # tests pool membership and the rejected attempt still has valid SQL FKs.
        with workflow_db.engine.begin() as connection:
            connection.execute(text("INSERT INTO places(place_id, name) VALUES (:id, :name)"),
                               {"id": "outside-active-pool", "name": "Outside planning fixture"})

        def invalid_itinerary(built, solver, status):
            itinerary, metrics = extract(built, solver, status)
            itinerary.days[0].activities[0].place_id = "outside-active-pool"
            return itinerary, metrics

        monkeypatch.setattr(engine, "extract_itinerary", invalid_itinerary)
        changed.budget.amount += 100_000
        turn = edit(turn, changed)
        assert turn["planning_outcome"] == "completed" and turn["itinerary"] == last_accepted
        assert client.get(trip_url).json() == last_view
        with workflow_db.sessions() as session:
            rejected = WorkflowPersistence(session, user).load_graph(UUID(turn["workflow_id"]))
            assert rejected.attempts[-1].result == "hard_violation"
            attempted = rejected.attempts[-1].itinerary_id
            assert rejected.outputs["validator"].is_valid and attempted != rejected.state.artifacts.itinerary_id
            assert rejected.artifacts[attempted]["days"][0]["activities"][0]["place_id"] == "outside-active-pool"
            assert session.scalar(select(ItineraryDayRecord.id).where(
                ItineraryDayRecord.itinerary_id == attempted)) is None

        monkeypatch.setattr(engine, "extract_itinerary", extract)
        build_model = engine.build_model

        def infeasible_model(planning_input, **kwargs):
            built = build_model(planning_input, **kwargs)
            built.model.add_bool_or([])
            return built

        monkeypatch.setattr(engine, "build_model", infeasible_model)
        changed.budget.amount += 100_000
        turn = edit(turn, changed)
        assert turn["planning_outcome"] == "completed" and turn["itinerary"] == last_accepted
        assert len(solves) == 7
        assert client.get(trip_url).json()["itinerary"] == last_accepted
        with workflow_db.sessions() as session:
            infeasible = WorkflowPersistence(session, user).load_graph(UUID(turn["workflow_id"]))
            assert infeasible.attempts[-1].result == "infeasible"
            attempted = infeasible.artifacts[infeasible.attempts[-1].itinerary_id]
            assert attempted["diagnostics"]["native_solver_status"] == "INFEASIBLE"

        monkeypatch.setattr(engine, "build_model", build_model)
        finish_graph = WorkflowPersistence.finish_graph

        def interrupted_snapshot(persistence, run):
            finish_graph(persistence, run)
            if run.planning_outcome == "completed":
                raise RuntimeError("Interrupted before chat transaction commit")

        monkeypatch.setattr(WorkflowPersistence, "finish_graph", interrupted_snapshot)
        changed.budget.amount += 100_000
        body = edit_body(turn, changed)
        assert client.post(route, json=body).status_code == 500
        checkpoint = client.get(checkpoint_url).json()
        assert checkpoint["revision"] == turn["revision"] and checkpoint["itinerary"] == last_accepted
        assert client.get(trip_url).json()["itinerary"] == last_accepted
        monkeypatch.setattr(WorkflowPersistence, "finish_graph", finish_graph)
        recovered = client.post(route, json=body)
        assert recovered.status_code == 201, recovered.text
        assert recovered.json()["planning_outcome"] == "completed"
        assert client.post(route, json=body).json() == recovered.json()
        assert len(solves) == 9
        # A failed turn keeps the unsaved itinerary on display, and that exact version stays savable.
        displayed = recovered.json()
        displayed_budget = changed.budget.amount
        monkeypatch.setattr(engine, "build_model", infeasible_model)
        changed.budget.amount += 100_000
        failed = edit(displayed, changed)
        monkeypatch.setattr(engine, "build_model", build_model)
        assert failed["planning_outcome"] == "completed"
        assert failed["trip_request"]["budget"]["amount"] == displayed_budget
        checkpoint = client.get(checkpoint_url).json()
        assert checkpoint["itinerary"] == displayed["itinerary"]
        assert checkpoint["itinerary_id"] == displayed["itinerary_id"]
        displayed_body = {"itinerary_id": displayed["itinerary_id"], "expected_revision": failed["revision"]}
        for stale in ({"itinerary_id": turn["saved_itinerary_id"]}, {"itinerary_id": str(accepted_id)},
                      {"expected_revision": displayed["revision"]}):
            assert client.post(save_url, json=displayed_body | stale).status_code == 409
        other, _, _ = seed(workflow_db)
        app.dependency_overrides[get_current_user_id] = lambda: other
        assert client.post(save_url, json=displayed_body).status_code == 404
        app.dependency_overrides[get_current_user_id] = lambda: user
        assert client.get(trip_url).json()["itinerary"] == last_accepted
        saved = client.post(save_url, json=displayed_body)
        assert saved.status_code == 200, saved.text
        assert saved.json()["saved_itinerary_id"] == displayed["itinerary_id"]
        assert saved.json() == client.get(checkpoint_url).json()
        assert client.post(save_url, json=displayed_body).json() == saved.json()
        assert client.get(trip_url).json()["itinerary"] == displayed["itinerary"]
        # Trip metadata comes from the saved version, not from the failed edit.
        assert client.get(f"/api/v1/trips/{itinerary['trip_id']}").json()["budget"] == displayed_budget
        saved_before_delete = client.get(trip_url).json()
        app.dependency_overrides[get_current_user_id] = lambda: other
        assert client.patch(chat_url, json={"title": "Forbidden"}).status_code == 404
        assert client.delete(chat_url).status_code == 404
        assert client.get('/api/v1/trips?saved_only=true').json() == []
        app.dependency_overrides[get_current_user_id] = lambda: user
        deleted = client.delete(chat_url)
        assert deleted.status_code == 204, deleted.text
        assert client.get(conversations_url).json() == []
        assert client.get(f"{chat_url}/messages").status_code == 404
        assert client.get(trip_url).json() == saved_before_delete
        assert client.get('/api/v1/trips?saved_only=true').json()[0]["trip_id"] == itinerary["trip_id"]
        assert client.get(f"/api/v1/trips/{itinerary['trip_id']}").json().get("conversation_id") is None
        assert client.post(route, json=body).status_code == 404
    components.planning_engine.plan.assert_not_called()
