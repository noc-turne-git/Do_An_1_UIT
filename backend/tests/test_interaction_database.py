"""PostgreSQL checks for the planning migration and operation transaction boundaries."""
from concurrent.futures import ThreadPoolExecutor
import asyncio
import os
from datetime import date
from uuid import UUID, uuid4
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from ai.orchestration.interaction_contracts import (
    InteractionAnswer, InteractionQuestion, SearchUsage, SupplementalSearchRequest, SupplementalSearchResult,
)
from ai.orchestration.search_quota import SearchLimits
from ai.orchestration.mock_workflow import fixture
from ai.orchestration.interaction_contracts import SearchPurpose
from app.db.models import SupplementalOperationRecord
from app.core.config import Settings
from app.repositories.artifacts import ArtifactRepository
from app.repositories.clarifications import ClarificationRepository
from app.repositories.supplemental_operations import SupplementalOperationRepository
from app.repositories.workflows import RequestRepository
from app.services.persistence import WorkflowPersistence
from shared.contracts import AnswerHistory, PendingQuestion, SelectionPolicy, TripRequest
from shared.errors import ApplicationError
from test_database import bootstrap_database, seed
from test_interaction_contracts import batch_payload
from test_planning_handoff import build, candidate, graph_data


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
def test_chat_resumes_committed_supplement_without_redispatch(workflow_db, graph_data, monkeypatch):
    from fastapi.testclient import TestClient

    from ai.orchestration.turns import ParsedTurn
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
        retry = await asyncio.wait_for(asyncio.to_thread(client.post, route, json=body), timeout=10)
        assert retry.status_code == 409, retry.text
        return SupplementalSearchResult(
            operation_id=batch.operation_id, input_revision=batch.input_revision, pool_artifact_id=batch.pool_artifact_id,
            candidates=[candidate("added")], usage={"catalog_queries": 1},
            outcomes=[{"target_id": batch.targets[0].target_id, "status": "FOUND", "place_ids": ["added"]}],
        )

    budget.evaluate.side_effect = missing_lunch
    components.place_agent.supplemental_capabilities = lambda: {(SearchPurpose.COVERAGE, "lunch")}
    components.place_agent.search_supplemental = AsyncMock(side_effect=search)
    parse = AsyncMock(return_value=ParsedTurn(TripRequest.model_validate(fixture("trip_request"))))
    monkeypatch.setattr("ai.interface._parse_turn", parse)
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
        with monkeypatch.context() as fault:
            fault.setattr(ConversationWorkflowPersistence, "finish_supplemental_search", crash_after_pool)
            assert client.post(route, json=body).status_code == 500
        with workflow_db.sessions() as session:
            turn = session.get(ConversationTurnRecord, identifier)
            assert turn.response_payload is None
            run = WorkflowPersistence(session, user).load_graph(turn.request_id)
            assert {place.place_id for place in run.outputs["place_agent"]} == {"required", "optional", "added"}
            assert "budget_module" not in run.outputs
            candidates_id = run.state.artifacts.candidates_id
        resumed = client.post(route, json=body)
        assert resumed.status_code == 201, resumed.text
        assert client.post(route, json=body).json() == resumed.json()
        with workflow_db.sessions() as session:
            run = WorkflowPersistence(session, user).load_graph(UUID(resumed.json()["workflow_id"]))
            assert run.outputs["planning_input_builder"].lineage.refs.candidates_id == candidates_id
    parse.assert_awaited_once()
    components.place_agent.search_supplemental.assert_awaited_once()
    assert len(dispatch_attempts) == 1
    assert budget.evaluate.await_count == 2
    components.planning_engine.plan.assert_not_called()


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

    from ai.orchestration.turns import ParsedTurn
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
    extraction = AsyncMock(return_value=ParsedTurn(TripRequest.model_validate(fixture("trip_request"))))
    monkeypatch.setattr("ai.interface._parse_turn", extraction)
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
        extraction.return_value = ParsedTurn(proposed)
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
    from ortools.sat.python import cp_model

    from ai.agents.budget.agent import BudgetAgent
    from ai.agents.budget.prices import load_metadata
    from ai.agents.llm import MockLLMAdapter
    from ai.agents.recommendation.agent import GoogleRecommendationAgent
    from ai.agents.recommendation.contracts import QueryGroup
    from ai.orchestration.graph_workflow import LangGraphOrchestrator
    from ai.orchestration.mock_workflow import mock_components
    from ai.orchestration.turns import ParsedTurn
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
    monkeypatch.setattr("ai.interface._parse_turn", AsyncMock(return_value=ParsedTurn(request)))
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
    solves = []
    native_solve = cp_model.CpSolver.solve

    def count_solve(solver, *args, **kwargs):
        solves.append(solver)
        return native_solve(solver, *args, **kwargs)

    monkeypatch.setattr(cp_model.CpSolver, "solve", count_solve)
    budget = BudgetAgent(settings, catalog, metadata, llm=MockLLMAdapter([TimeoutError()] * 12))
    app = create_app(Settings(_env_file=None, database_url=None))
    app.dependency_overrides[get_current_user_id] = lambda: user
    app.dependency_overrides[get_session] = workflow_db.session
    app.dependency_overrides[get_graph_orchestrator] = lambda: LangGraphOrchestrator(
        components, budget_agent=budget, interactions_enabled=True, interactions_account_only=True,
        require_destination_timezone=True, defaults=fixture("planner_defaults"), execute_handoff=True,
    )

    with TestClient(app, raise_server_exceptions=False) as client:
        route = "/api/v1/chat/messages"

        def answer_body(turn, question, action):
            return {
                "input_id": str(uuid4()), "content": "Xác nhận", "conversation_id": turn["conversation_id"],
                "workflow_id": turn["workflow_id"], "episode_id": turn["episode_id"],
                "question_id": question["question_id"], "expected_revision": turn["revision"],
                "expected_input_revision": turn["input_revision"], "expected_transitions": turn["transitions"],
                "planning_answer": {"question_id": question["question_id"],
                                    "expected_input_revision": turn["input_revision"], "action": action},
            }

        first = client.post(route, json={"input_id": str(uuid4()), "content": "Tìm khách sạn Đà Lạt"})
        assert first.status_code == 201, first.text
        turn = first.json()
        question, = turn["questions"]
        assert question["fields"] == ["accommodation_nights"]
        nights_body = answer_body(turn, question, {"kind": "confirm_accommodation_nights", "nights": 2})
        save = WorkflowPersistence.save_graph

        def fail_after_facts(persistence, run):
            save(persistence, run)
            if run.interaction and run.interaction.budget_facts.accommodation_nights is not None:
                raise RuntimeError("fault after staging accommodation facts")

        with monkeypatch.context() as fault:
            fault.setattr(WorkflowPersistence, "save_graph", fail_after_facts)
            assert client.post(route, json=nights_body).status_code == 500
        with workflow_db.sessions() as session:
            saved = WorkflowPersistence(session, user).load_graph(UUID(turn["workflow_id"]))
            assert not saved.answers_history
            assert saved.interaction.budget_facts.accommodation_nights is None
            assert str(saved.pending_questions[0].question_id) == question["question_id"]
        checkpoint = client.get(f"/api/v1/chat/conversations/{turn['conversation_id']}/checkpoint").json()
        assert checkpoint["revision"] == turn["revision"]
        second = client.post(route, json=nights_body)
        assert second.status_code == 201, second.text
        turn = second.json()
        question, = turn["questions"]
        assert question["fields"] == ["room_occupancies"]
        assert not solves
        evidence = question["interaction"]["evidence"]
        body = answer_body(turn, question, {
            "kind": "confirm_price_facts", "place_id": hotel_id, "tariff_fingerprint": evidence["tariff_fingerprint"],
            "selection": {"room_occupancies": [2, 1]},
        })
        final = client.post(route, json=body)
        assert final.status_code == 201, final.text
        turn = final.json()
        assert client.post(route, json=body).json() == turn
        assert turn["planning_outcome"] == turn["workflow_status"] == "completed", turn
        assert len(solves) == 1
        itinerary = turn["itinerary"]
        assert itinerary["selected_hotel_id"] == hotel_id and itinerary["hotel_nights"] == 2
        assert {(day["start_location_id"], day["end_location_id"]) for day in itinerary["days"]} == {(hotel_id, hotel_id)}
        assert hotel["name"] in turn["assistant"]["content"]
        checkpoint_url = f"/api/v1/chat/conversations/{turn['conversation_id']}/checkpoint"
        result_url = f"/api/v1/requests/{turn['workflow_id']}/result"
        assert client.get(checkpoint_url).json()["itinerary"] == itinerary
        assert client.get(result_url).json() == itinerary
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
        assert client.get(trip_url).json()["itinerary"] == itinerary
        parsed = loaded.outputs["request_parser"]

        def edit_body(turn, proposed):
            monkeypatch.setattr("ai.interface._parse_turn", AsyncMock(return_value=ParsedTurn(proposed)))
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

        extract = engine.extract_itinerary
        monkeypatch.setattr(engine, "extract_itinerary", lambda built, solver, _: extract(built, solver, "UNKNOWN"))
        changed = parsed.model_copy(deep=True)
        changed.budget.amount += 100_000
        turn = edit(turn, changed)
        assert turn["planning_outcome"] == "timeout" and turn["itinerary"] is None
        assert turn["workflow_status"] == "awaiting_relaxation"
        assert client.get(checkpoint_url).json()["itinerary"] is None
        assert client.get(trip_url).status_code == 404
        assert client.get(result_url).status_code == 409
        with workflow_db.sessions() as session:
            timed_out = WorkflowPersistence(session, user).load_graph(UUID(turn["workflow_id"]))
            assert timed_out.state.artifacts.itinerary_id != accepted_id
            assert timed_out.state.artifacts.validation_result_id is None
            assert ArtifactRepository(session, user).get(accepted_id).payload == itinerary

        monkeypatch.setattr(engine, "extract_itinerary", extract)
        turn = edit(turn, timed_out.outputs["request_parser"])
        assert turn["planning_outcome"] == "completed"
        assert len(solves) == 3 and client.get(trip_url).status_code == 200

        # Feed a schema-valid schedule with an out-of-pool activity to the
        # actual Validator. The rejected artifact must survive the SQL FKs.
        def invalid_itinerary(built, solver, status):
            itinerary, metrics = extract(built, solver, status)
            itinerary.days[0].activities[0].place_id = "outside-active-pool"
            return itinerary, metrics

        monkeypatch.setattr(engine, "extract_itinerary", invalid_itinerary)
        changed.budget.amount += 100_000
        turn = edit(turn, changed)
        assert turn["planning_outcome"] == "validation_failed" and turn["itinerary"] is None
        assert client.get(trip_url).status_code == 404
        with workflow_db.sessions() as session:
            rejected = WorkflowPersistence(session, user).load_graph(UUID(turn["workflow_id"]))
            assert rejected.attempts[-1].result == "hard_violation"
            assert not rejected.outputs["validator"].is_valid
            assert rejected.outputs["planning_engine"].days[0].activities[0].place_id == "outside-active-pool"

        monkeypatch.setattr(engine, "extract_itinerary", extract)
        build_model = engine.build_model

        def infeasible_model(planning_input):
            built = build_model(planning_input)
            built.model.add_bool_or([])
            return built

        monkeypatch.setattr(engine, "build_model", infeasible_model)
        changed.budget.amount += 100_000
        turn = edit(turn, changed)
        assert turn["planning_outcome"] == "infeasible" and turn["itinerary"] is None
        assert len(solves) == 5 and client.get(trip_url).status_code == 404
        with workflow_db.sessions() as session:
            infeasible = WorkflowPersistence(session, user).load_graph(UUID(turn["workflow_id"]))
            assert infeasible.attempts[-1].result == "infeasible"
            assert infeasible.outputs["planning_engine"].diagnostics.native_solver_status == "INFEASIBLE"
            assert "validator" not in infeasible.outputs

        monkeypatch.setattr(engine, "build_model", build_model)
        save_graph = WorkflowPersistence.save_graph

        def interrupted_snapshot(persistence, run):
            save_graph(persistence, run)
            if run.planning_outcome == "completed":
                raise RuntimeError("Interrupted before chat transaction commit")

        monkeypatch.setattr(WorkflowPersistence, "save_graph", interrupted_snapshot)
        changed.budget.amount += 100_000
        body = edit_body(turn, changed)
        assert client.post(route, json=body).status_code == 500
        checkpoint = client.get(checkpoint_url).json()
        assert checkpoint["revision"] == turn["revision"] and checkpoint["planning_outcome"] == "infeasible"
        assert client.get(trip_url).status_code == 404
        monkeypatch.setattr(WorkflowPersistence, "save_graph", save_graph)
        recovered = client.post(route, json=body)
        assert recovered.status_code == 201, recovered.text
        assert recovered.json()["planning_outcome"] == "completed"
        assert client.post(route, json=body).json() == recovered.json()
        assert len(solves) == 7
    components.planning_engine.plan.assert_not_called()
