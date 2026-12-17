"""Authenticated persistence API. Sync routes keep SQLAlchemy off the event loop."""
import asyncio
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.api.auth import get_current_user_id
from app.db.session import get_session
from shared.contracts import TripRequest, AnswerHistory, Itinerary
from app.db.models import PlaceRecord
from app.repositories.workflows import TripRepository, RequestRepository
from app.repositories.artifacts import ArtifactRepository
from app.services.persistence import WorkflowPersistence
from ai.interface import LangGraphOrchestrator, GraphRun
from ai.orchestration.planning_handoff import PlanningHandoff
from app.services.workflow_factory import get_mock_graph_orchestrator

router = APIRouter(prefix='/api/v1', tags=['Persistence'])


class TripCreate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    title: str | None = None


class TripView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    trip_id: UUID
    user_id: UUID
    title: str | None


class TripItineraryView(BaseModel):
    itinerary: Itinerary
    place_names: dict[str, str]


class RequestView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    request_id: UUID
    trip_id: UUID
    schema_version: str
    status: str
    current_step: str
    clarification_round: int
    max_clarification_rounds: int
    destination_round: int
    retry_count: int


class RunInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    trip_request: TripRequest
    answer_raw: str | None = None
    expected_transitions: int | None = None
    answer: AnswerHistory | None = None
    episode_id: UUID | None = None
    question_id: UUID | None = None


@router.post('/trips', response_model=TripView, status_code=201)
def create_trip(body: TripCreate, user: UUID = Depends(get_current_user_id), session: Session = Depends(get_session)):
    return TripRepository(session, user).create(title=body.title)


@router.get('/trips/{trip_id}', response_model=TripView)
def get_trip(trip_id: UUID, user: UUID = Depends(get_current_user_id), session: Session = Depends(get_session)):
    return TripRepository(session, user).get(trip_id)


@router.get('/trips/{trip_id}/itinerary', response_model=TripItineraryView)
def get_trip_itinerary(trip_id: UUID, user: UUID = Depends(get_current_user_id),
                       session: Session = Depends(get_session)):
    repository = ArtifactRepository(session, user)
    artifact = repository.latest_itinerary_for_trip(trip_id)
    if artifact is None:
        raise HTTPException(404, 'Itinerary not found')
    workflow = repository.request(artifact.request_id)
    snapshot = workflow.graph_snapshot
    if snapshot is not None and (workflow.status != 'completed' or snapshot.get('final_result') is None
            or snapshot['state']['artifacts'].get('itinerary_id') != str(artifact.artifact_id)):
        raise HTTPException(404, 'Itinerary not found')
    itinerary = Itinerary.model_validate(artifact.payload)
    place_ids = {activity.place_id for day in itinerary.days for activity in day.activities}
    names = session.execute(select(PlaceRecord.place_id, PlaceRecord.name)
                            .where(PlaceRecord.place_id.in_(place_ids)))
    return TripItineraryView(itinerary=itinerary, place_names=dict(names.tuples().all()))


@router.post('/trips/{trip_id}/requests', response_model=RequestView, status_code=201)
def create_request(trip_id: UUID, user: UUID = Depends(get_current_user_id), session: Session = Depends(get_session)):
    return RequestRepository(session, user).create(trip_id)


@router.get('/requests/{request_id}', response_model=RequestView)
def get_request(request_id: UUID, user: UUID = Depends(get_current_user_id), session: Session = Depends(get_session)):
    return RequestRepository(session, user).get(request_id)


@router.get('/requests/{request_id}/artifacts/{artifact_type}')
def latest_artifact(request_id: UUID, artifact_type: str, user: UUID = Depends(get_current_user_id),
                    session: Session = Depends(get_session)):
    from app.services.persistence import TYPES
    if artifact_type not in TYPES.values():
        raise HTTPException(422, 'Invalid artifact type')
    row = RequestRepository(session, user).get(request_id)
    if row.graph_snapshot is not None:
        from ai.orchestration.workflow_state import STEPS, REFS
        run = WorkflowPersistence(session, user).load_graph(request_id)
        step = next(s for s, kind in TYPES.items() if kind == artifact_type)
        identifier = getattr(run.state.artifacts, REFS[STEPS.index(step)])
        artifact = ArtifactRepository(session, user).get(identifier) if identifier else None
    else:
        artifact = ArtifactRepository(session, user).latest(request_id, artifact_type)
    if artifact is None:
        raise HTTPException(404, 'Artifact not found')
    return dict(artifact_id=artifact.artifact_id, request_id=artifact.request_id,
        artifact_type=artifact.artifact_type, parent_artifact_id=artifact.parent_artifact_id,
        is_latest=artifact.is_latest, schema_version=artifact.schema_version,
        payload=(TripRequest.model_validate(artifact.payload).model_dump(mode='json')
                 if artifact_type == 'trip_request' else artifact.payload))


@router.post('/requests/{request_id}/mock-run', response_model=GraphRun)
def persist_mock_run(request_id: UUID, body: RunInput, user: UUID = Depends(get_current_user_id),
                     session: Session = Depends(get_session),
                     graph: LangGraphOrchestrator = Depends(get_mock_graph_orchestrator)):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    persistence = WorkflowPersistence(session, user)
    row = persistence.request(request_id, lock=True)
    previous = None
    if row.status in {'clarifying', 'awaiting_relaxation'}:
        if body.answer_raw is None and body.answer is None:
            raise HTTPException(422, 'answer_raw is required to resume')
        previous = persistence.load_graph(request_id)
        if body.expected_transitions is not None and previous.transitions != body.expected_transitions:
            raise HTTPException(409, 'Workflow changed; reload before resuming')
        if previous.pending_questions and body.answer is None and (
                body.episode_id is None or body.question_id is None):
            raise HTTPException(409, 'Answer requires the issued episode_id and question_id')
    elif row.status in {'parsing', 'planning'} and row.graph_snapshot is not None:
        previous = persistence.load_graph(request_id)
    elif row.status != 'parsing':
        raise HTTPException(409, 'Create a new request for a new run')
    if previous is not None and previous.interaction is not None:
        raise HTTPException(409, 'Resume this workflow through its chat conversation')
    graph.persistence = persistence
    return asyncio.run(graph.run_turn(body.trip_request,
            current_date=datetime.now(ZoneInfo('Asia/Ho_Chi_Minh')).date(), previous=previous,
            answer_raw=body.answer_raw, answer=body.answer, trip_id=row.trip_id, request_id=request_id,
            workflow_id=request_id if previous else None, episode_id=body.episode_id,
            question_id=body.question_id, expected_transitions=body.expected_transitions)).run


@router.get('/requests/{request_id}/run', response_model=GraphRun)
def get_run(request_id: UUID, user: UUID = Depends(get_current_user_id),
            session: Session = Depends(get_session)):
    return WorkflowPersistence(session, user).load_graph(request_id)


@router.get('/requests/{request_id}/planning-handoff', response_model=PlanningHandoff)
def get_planning_handoff(request_id: UUID, user: UUID = Depends(get_current_user_id),
                         session: Session = Depends(get_session)):
    run = WorkflowPersistence(session, user).load_graph(request_id)
    output = run.outputs.get("planning_input_builder")
    if not isinstance(output, PlanningHandoff) or run.state.artifacts.planning_input_id is None:
        raise HTTPException(409, 'Workflow has no current PlanningHandoff')
    return output


@router.get('/requests/{request_id}/result')
def get_result(request_id: UUID, user: UUID = Depends(get_current_user_id),
               session: Session = Depends(get_session)):
    run = WorkflowPersistence(session, user).load_graph(request_id)
    if run.state.status != 'completed' or run.final_result is None:
        raise HTTPException(409, 'Workflow has no accepted final result')
    return run.final_result
