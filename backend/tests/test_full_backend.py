"""Offline QA: contracts, component boundaries, API and storage infrastructure.

These tests do not certify the mock Engine/Validator business algorithms.
"""
import asyncio
import socket
from copy import deepcopy
from datetime import date
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import configure_mappers
from sqlalchemy.schema import CreateTable

import app
from ai.agents import interfaces
from app.core.config import Settings
from shared.errors import ApplicationError
from app.db.base import Base
from app.db.models import ArtifactRecord, TripRecord, WorkflowRecord
from app.db.session import Database, postgres_url
from app.main import create_app
from app.models import (CostedPlaceCandidate, DestinationResult, Itinerary,
                        PlaceCandidate, PlanningInput, TimeConstraints, TripRequest,
                        ValidationResult, WorkflowState)
from app.repositories.artifacts import ArtifactRepository
from ai.planning.constraint_planner import DeterministicConstraintPlanner, PlannerDefaults
from ai.workflows.planning.mock_workflow import fixture, mock_components
from ai.workflows.planning.graph_workflow import LangGraphOrchestrator, GraphRun
from ai.workflows.planning.workflow_state import STEPS

METHODS = ("parse", "select", "build", "find", "estimate", "build", "plan", "validate", "explain")
@pytest.fixture(autouse=True)
def offline(monkeypatch):
    """Block external connections; Windows asyncio needs a loopback socketpair."""
    original_connect = socket.socket.connect
    original_connect_ex = socket.socket.connect_ex
    def connect(sock, address):
        if isinstance(address, tuple) and address[0] in {"127.0.0.1", "::1"}:
            return original_connect(sock, address)
        return denied()
    def connect_ex(sock, address):
        if isinstance(address, tuple) and address[0] in {"127.0.0.1", "::1"}:
            return original_connect_ex(sock, address)
        return denied()
    def denied(*args, **kwargs):
        raise AssertionError("Network is forbidden in offline backend QA")
    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    monkeypatch.setattr(socket, "create_connection", denied)


def execute(components=None, data=None, **kwargs):
    return asyncio.run(LangGraphOrchestrator(components or mock_components(),
        defaults=fixture("planner_defaults")).run(
        TripRequest.model_validate(data or fixture("trip_request")),
        current_date=date(2026, 11, 2), **kwargs))


@pytest.mark.parametrize("mutation", ["duplicate", "unknown_price", "matrix_negative"])
def test_planning_input_integrity(mutation):
    data = fixture("planning_input")
    if mutation == "duplicate":
        data["candidate_places"].append(deepcopy(data["candidate_places"][0]))
    elif mutation == "unknown_price":
        data["candidate_places"][0]["price_status"] = "UNKNOWN"
    elif mutation == "matrix_mode":
        data["travel_distance_matrix"]["mode"] = "walking"
    elif mutation == "matrix_negative":
        data["travel_time_matrix"]["values"][0][1] = -1
    else:
        data["travel_time_matrix"]["locations"][1] = data["travel_time_matrix"]["locations"][0]
    with pytest.raises(ValidationError):
        PlanningInput.model_validate(data)


def test_itinerary_status_agrees_with_solver_diagnostics():
    """Open contract gap: a feasible itinerary must not claim solver infeasible."""
    data = fixture("itinerary")
    data["diagnostics"]["solver_status"] = "infeasible"
    with pytest.raises(ValidationError):
        Itinerary.model_validate(data)


@pytest.mark.parametrize("step,method,ref", [
    ("planning_input_builder", "build", "planning_input_id"),
    ("validator", "validate", "validation_result_id"),
])
def test_cross_module_trip_id_rejected_before_saving(step, method, ref):
    components = mock_components()
    original = getattr(getattr(components, step), method)
    async def changed_id(*args, **kwargs):
        output = await original(*args, **kwargs)
        return output.model_copy(update={"trip_id": __import__("uuid").uuid4()})
    setattr(getattr(components, step), method, changed_id)
    result = execute(components)
    assert result.state.status == "failed"
    assert result.state.current_step == step
    assert result.errors[-1].message.startswith("[planning_input_inconsistent]")
    assert getattr(result.state.artifacts, ref) is None
    assert step not in result.state.completed_steps


def test_cancellation_propagates():
    components = mock_components()
    components.place_agent.find = AsyncMock(side_effect=asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        execute(components)


def test_workflow_artifacts_roundtrip_and_snapshot_independence():
    result = execute()
    assert GraphRun.model_validate_json(result.model_dump_json()) == result
    assert len(set(result.state.artifacts.model_dump().values())) == 8
    first = result.checkpoints[0].model_dump_json()
    itinerary = result.artifacts[result.state.artifacts.itinerary_id]
    result.final_result.summary.summary_message = "changed locally"
    assert itinerary["summary"]["summary_message"] != "changed locally"
    result.state.completed_steps.clear()
    assert result.checkpoints[0].model_dump_json() == first


@pytest.mark.parametrize("body,status", [({}, 422)])
def test_api_invalid_request_envelope(body, status):
    from app.db.session import get_session
    application = create_app(Settings(_env_file=None, database_url=None))
    application.dependency_overrides[get_session] = lambda: MagicMock()
    with TestClient(application) as client:
        response = client.post("/api/v1/shared-trips/view", json=body)
        assert response.status_code == status
        assert response.json()["error"]["code"] == "invalid_request"


def test_chat_progress_reports_only_the_active_turn(monkeypatch):
    from uuid import uuid4

    from httpx import ASGITransport, AsyncClient

    from ai.workflows.planning.progress import report_planning_stage
    from ai.workflows.turns import TurnResult
    from shared.contracts import TripRequest
    from support import confirmed_trip_request
    from app.api.auth import ChatPrincipal, get_chat_principal
    from app.db.models import ConversationRecord, MessageRecord
    from app.db.session import get_session
    from app.services.conversations import ConversationRepository

    api = create_app(Settings(_env_file=None, database_url=None))
    progress_id = str(uuid4())
    user_id = uuid4()
    session = MagicMock(bind=None)
    session.get.return_value = None
    def fill_sequences():
        for sequence, call in enumerate(session.add.call_args_list, 1):
            if isinstance(call.args[0], MessageRecord):
                call.args[0].memory_seq = sequence
    session.flush.side_effect = fill_sequences
    from app.services.workflow_factory import get_graph_orchestrator
    from types import SimpleNamespace

    api.dependency_overrides[get_graph_orchestrator] = lambda: SimpleNamespace()
    api.dependency_overrides[get_session] = lambda: session
    principal = ChatPrincipal(user_id=user_id)
    api.dependency_overrides[get_chat_principal] = lambda: principal
    monkeypatch.setattr(ConversationRepository, 'create', lambda _: ConversationRecord(
        conversation_id=uuid4(), user_id=user_id, revision=0))

    async def check():
        async with AsyncClient(transport=ASGITransport(app=api), base_url='http://test') as client:
            headers = {'X-Chat-Progress-ID': progress_id}

            async def turn(*args, **kwargs):
                nonlocal principal
                data = confirmed_trip_request()
                data['budget'].update(amount=7_000_000, scope='whole_trip')
                trip_request = TripRequest.model_validate(data)
                for stage in ('finding_places', 'estimating_budget', 'building_itinerary'):
                    report_planning_stage(stage, trip_request)
                    response = await client.get('/api/v1/chat/progress', headers=headers)
                    assert response.json() == {'stage': stage, 'trip_request': trip_request.model_dump(mode='json')}
                    assert response.headers['Cache-Control'] == 'no-store'
                other = await client.get('/api/v1/chat/progress', headers={'X-Chat-Progress-ID': str(uuid4())})
                assert other.json() == {'stage': None}
                principal = ChatPrincipal(user_id=uuid4())
                foreign = await client.get('/api/v1/chat/progress', headers=headers)
                assert foreign.json() == {'stage': None}
                principal = ChatPrincipal(user_id=user_id)
                return TurnResult(None, 'Đã xử lý')

            monkeypatch.setattr('app.api.chat.run_turn', turn)
            response = await client.post('/api/v1/chat/messages', headers=headers, json={'content': 'Đi Đà Lạt'})
            assert response.status_code == 201, response.text
            finished = await client.get('/api/v1/chat/progress', headers=headers)
            assert finished.json() == {'stage': None}

    asyncio.run(check())


def test_api_lifespan_and_cors_preflight():
    api = create_app(Settings(_env_file=None, database_url=None))
    with TestClient(api) as client:
        database = api.state.database
        database.dispose = MagicMock(wraps=database.dispose)
        for origin, status in [("http://localhost:5173", 200), ("https://denied.example", 400)]:
            response = client.options("/api/v1/requests/{request_id}/run", headers={
                "Origin": origin, "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type"})
            assert response.status_code == status
        assert client.put("/api/v1/health").status_code == 405
        assert client.get("/unknown").status_code == 404
    database.dispose.assert_called_once()


def test_config_environment_overrides_dotenv(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("LLM_MODEL=file-model\n", encoding="utf-8")
    monkeypatch.setenv("LLM_MODEL", "environment-model")
    assert Settings(_env_file=env, database_url=None).llm_model == "environment-model"


def test_orm_metadata_postgresql_ddl_and_relationships():
    configure_mappers()
    assert len(Base.metadata.tables) == 30
    assert 'supplemental_operations' in Base.metadata.tables
    assert 'workflows' not in Base.metadata.tables and 'artifacts' not in Base.metadata.tables
    for table in Base.metadata.sorted_tables:
        assert 'CREATE TABLE' in str(CreateTable(table).compile(dialect=postgresql.dialect()))
    assert 'state' not in WorkflowRecord.__table__.c
    assert ArtifactRecord.__tablename__ == 'workflow_artifacts'


@pytest.mark.parametrize("failure", [False, True])
def test_session_transaction_context_and_cleanup(failure, monkeypatch):
    monkeypatch.setattr('app.db.session.event.listen', lambda *args: None)
    database = Database(Settings(_env_file=None, database_url=None))
    session = MagicMock()
    session.info = {}
    session.__enter__.return_value = session
    factory = MagicMock(return_value=session)
    database.sessions = factory
    generator = database.session()
    assert next(generator) is session
    if failure:
        with pytest.raises(RuntimeError, match="rollback"):
            generator.throw(RuntimeError("rollback"))
        session.rollback.assert_called_once()
        session.commit.assert_not_called()
    else:
        with pytest.raises(StopIteration):
            next(generator)
        session.commit.assert_called_once()
        session.rollback.assert_not_called()
    session.__exit__.assert_called_once()


def test_database_no_config_and_connection_error():
    database = Database(Settings(_env_file=None, database_url=None))
    with pytest.raises(ApplicationError) as error:
        next(database.session())
    assert error.value.code == "database_not_configured"
    database.sessions = MagicMock(side_effect=OperationalError("offline", {}, Exception("connection refused")))
    with pytest.raises(OperationalError):
        next(database.session())
    assert postgres_url("postgresql://u:p@localhost/test").drivername == "postgresql+psycopg"
    with pytest.raises(ValueError):
        postgres_url("sqlite:///test.db")


def test_repository_add_and_get_without_implicit_commit():
    from uuid import uuid4
    session, user, request = MagicMock(), uuid4(), uuid4()
    session.scalar.side_effect = [WorkflowRecord(request_id=request), None]
    repository = ArtifactRepository(session, user)
    payload = TripRequest.model_validate(fixture("trip_request"))
    record = repository.add(request, "trip_request", payload)
    assert record.payload == payload.model_dump(mode="json")
    session.add.assert_called_once_with(record)
    session.flush.assert_called_once()
    session.commit.assert_not_called()
