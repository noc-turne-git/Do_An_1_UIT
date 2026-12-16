"""PostgreSQL checks for the planning migration and operation transaction boundaries."""
from concurrent.futures import ThreadPoolExecutor
import asyncio
import os
from datetime import date
from uuid import uuid4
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
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    db, config = bootstrap_database(url)
    command.upgrade(config, "20261125_google_maps_requests")
    command.upgrade(config, "20261124_destination_rounds")
    # These migrations only use the canonical workflow tables. The full suite
    # separately exercises their place in canonical@head with pgvector installed.
    revisions = ("20261217_supplemental_ops", "20261217_planning_questions", "20261217_merge_workflow_heads")
    from pathlib import Path
    from importlib.util import module_from_spec, spec_from_file_location

    for name in revisions:
        path = Path(__file__).resolve().parents[1] / "alembic" / "versions" / f"{name}.py"
        spec = spec_from_file_location(name, path)
        module = module_from_spec(spec)
        spec.loader.exec_module(module)
        with db.engine.begin() as connection, Operations.context(MigrationContext.configure(connection)):
            module.upgrade()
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
    extraction.assert_awaited_once()
    budget.evaluate.assert_awaited_once()
    components.planning_engine.plan.assert_not_called()


@pytest.mark.postgres
def test_supplemental_catalog_read_prioritizes_price_and_leaves_catalog_intact(workflow_db):
    import json
    from sqlalchemy import text
    from app.repositories.place_catalog import PlaceCatalog

    with workflow_db.engine.begin() as connection:
        # These three catalog columns have no vector dependency and are the
        # projection used by the supplemental read in the full migration chain.
        connection.execute(text("""ALTER TABLE places ADD COLUMN IF NOT EXISTS area_id text,
          ADD COLUMN IF NOT EXISTS primary_taxonomy text, ADD COLUMN IF NOT EXISTS taxonomy_tags text[]"""))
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
