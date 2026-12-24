"""Authenticated persistence API. Sync routes keep SQLAlchemy off the event loop."""
import asyncio
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.api.auth import get_current_user_id
from app.db.session import get_session
from shared.contracts import TripRequest, AnswerHistory, Itinerary
from app.db.models import PlaceRecord, ConversationRecord, TripRecord, WorkflowRequestRecord, ArtifactRecord
from app.repositories.workspace import WorkspaceRepository, catalog_image
from app.models.workspace import TripCreate, TripView
from app.repositories.workflows import TripRepository, RequestRepository
from app.repositories.artifacts import ArtifactRepository
from app.services.persistence import WorkflowPersistence
from ai.interface import LangGraphOrchestrator, GraphRun
from ai.workflows.planning.service import PlanTripService
from app.services.workflow_factory import CatalogGraph, get_graph_orchestrator
from app.services.planning import RouteData, planning_input
from ai.workflows.planning.planning_handoff import PlanningHandoff

router = APIRouter(prefix='/api/v1', tags=['Persistence'])


class TripWorkspaceDetails(BaseModel):
    destination: str | None = None
    travelers: int | None = None
    budget_total_vnd: int | None = None
    interests: list[str] = Field(default_factory=list)
    pace: str | None = None
    transport_modes: list[str] = Field(default_factory=list)
    constraints: list[str] = Field(default_factory=list)
    place_coordinates: dict[str, tuple[float, float]] = Field(default_factory=dict)


class TripItineraryView(BaseModel):
    itinerary: Itinerary
    place_names: dict[str, str]
    details: TripWorkspaceDetails | None = Field(default=None, exclude_if=lambda value: value is None)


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
    fields = body.model_dump()
    if body.cover_url:
        fields['cover_url'] = str(body.cover_url)
    return TripRepository(session, user).create(**fields)


def list_saved_trips(session: Session, user: UUID, *, limit: int, offset: int, archived: bool = False):
    rows = session.execute(select(TripRecord, ArtifactRecord.payload)
        .join(WorkflowRequestRecord, WorkflowRequestRecord.trip_id == TripRecord.trip_id)
        .join(ArtifactRecord, (ArtifactRecord.request_id == WorkflowRequestRecord.request_id)
              & (ArtifactRecord.artifact_id == TripRecord.saved_itinerary_id))
        .where(TripRecord.user_id == user, ArtifactRecord.artifact_type == 'itinerary',
               TripRecord.archived_at.is_not(None) if archived else TripRecord.archived_at.is_(None))
        .order_by(TripRecord.created_at.desc(), TripRecord.trip_id).offset(offset).limit(limit))
    entries = list(rows)
    place_ids = list(dict.fromkeys(
        activity.get('place_id')
        for _, payload in entries
        for day in payload.get('days', [])
        for activity in day.get('activities', [])
        if isinstance(activity.get('place_id'), str)
    ))
    photos = {
        place_id: value
        for place_id, value in session.execute(
            select(PlaceRecord.place_id, PlaceRecord.photos).where(PlaceRecord.place_id.in_(place_ids))
        )
    } if place_ids else {}

    trips = []
    for trip, payload in entries:
        fields = TripView.model_validate(trip).model_dump()
        days = payload.get('days', [])
        fields['start_date'] = days[0].get('date') if days else None
        fields['end_date'] = days[-1].get('date') if days else None
        if not fields['cover_url']:
            cover = next((
                (image, item.get('attributions'))
                for day in days
                for activity in day.get('activities', [])
                for item in (photos.get(activity.get('place_id')) or [])
                if (image := catalog_image([item])) is not None
            ), None)
            fields['cover_url'] = str(cover[0]) if cover else None
            attributions = cover[1] if cover else None
            fields['cover_attribution'] = ' · '.join(
                value for value in attributions if isinstance(value, str)
            ) if isinstance(attributions, list) else None
        trips.append(TripView.model_validate(fields))
    return trips


@router.get('/trips/{trip_id}', response_model=TripView)
def get_trip(trip_id: UUID, user: UUID = Depends(get_current_user_id), session: Session = Depends(get_session)):
    trip = WorkspaceRepository(session, user).accessible(trip_id)
    conversation_id = session.scalar(select(ConversationRecord.conversation_id).where(
        ConversationRecord.trip_id == trip_id, ConversationRecord.user_id == user,
    ).order_by(ConversationRecord.updated_at.desc()).limit(1))
    return TripView.model_validate(trip).model_copy(update={'conversation_id': conversation_id})


@router.get('/trips/{trip_id}/itinerary', response_model=TripItineraryView)
def get_trip_itinerary(trip_id: UUID, user: UUID = Depends(get_current_user_id),
                       session: Session = Depends(get_session), include_details: bool = False):
    repository = ArtifactRepository(session, user)
    trip = repository.trip(trip_id)
    accepted = repository.accepted_itinerary_for_trip(trip_id, artifact_id=trip.saved_itinerary_id)
    if accepted is None:
        raise HTTPException(404, 'Itinerary not found')
    artifact, snapshot = accepted
    itinerary = Itinerary.model_validate(artifact.payload)
    place_ids = {activity.place_id for day in itinerary.days for activity in day.activities}
    place_ids.update(place_id for place_id, price in itinerary.price_snapshots.items()
                     if price.evaluated_status == "UNKNOWN")
    place_ids.update(key for day in itinerary.days for key in (day.start_location_id, day.end_location_id) if key)
    snapshot = snapshot or {}
    refs = snapshot.get("state", {}).get("artifacts", {})
    if refs.get("itinerary_id") == str(artifact.artifact_id):
        handoff = snapshot.get("outputs", {}).get("planning_input_builder", {})
    else:
        # The selected itinerary may predate the active workflow outputs.
        # Its recorded dependencies identify the immutable handoff used by that solve.
        entry = (snapshot.get("interaction") or {}).get("lineage", {}).get(str(artifact.artifact_id), {})
        handoff_id = entry.get("dependencies", {}).get("planning_input_id")
        historical = repository.get(UUID(handoff_id)) if handoff_id else None
        handoff = (historical.payload if historical is not None
                   and historical.request_id == artifact.request_id
                   and historical.artifact_type == "planning_input" else {})
    evaluated = handoff.get('budget_evaluation', {}).get('places', [])
    candidates = {item["place_id"]: item["candidate"] for item in evaluated
                  if item["place_id"] in place_ids and item.get("candidate")}
    names = {item["place_id"]: item["candidate"]["name"] for item in evaluated
             if item["place_id"] in place_ids and item.get("candidate", {}).get("name")}
    # Older accepted snapshots may lack graph lineage. The itinerary's price
    # snapshots still reference the immutable evaluation used by the solve.
    evaluation_ids = {price.evaluation_artifact_id for place_id, price in itinerary.price_snapshots.items()
                      if place_id in place_ids - names.keys() and price.evaluation_artifact_id is not None}
    for evaluation_id in evaluation_ids:
        evaluation = repository.get(evaluation_id)
        if (evaluation is not None and evaluation.request_id == artifact.request_id
                and evaluation.artifact_type == "costed_candidates"):
            for item in evaluation.payload.get("places", []):
                place_id = item["place_id"]
                if (place_id in place_ids - names.keys() and place_id in itinerary.price_snapshots
                        and itinerary.price_snapshots[place_id].evaluation_artifact_id == evaluation_id
                        and item.get("candidate", {}).get("name")):
                    names[place_id] = item["candidate"]["name"]
                    candidates[place_id] = item["candidate"]
    remaining = place_ids - names.keys()
    if remaining:
        rows = session.execute(select(PlaceRecord.place_id, PlaceRecord.name)
                               .where(PlaceRecord.place_id.in_(remaining)))
        names.update(rows.tuples().all())
    details = None
    if include_details:
        request = handoff.get('request') or {}
        destination = request.get('destination') or {}
        travelers = request.get('travelers') or {}
        adults, children = travelers.get('adults'), travelers.get('children')
        preferences = request.get('preferences') or {}
        coordinates = {}
        for place_id, candidate in candidates.items():
            location = candidate.get('location') or {}
            if location.get('latitude') is not None and location.get('longitude') is not None:
                coordinates[place_id] = (location['latitude'], location['longitude'])
        for place_id, location in (handoff.get('endpoint_locations') or {}).items():
            if place_id in place_ids and location.get('latitude') is not None and location.get('longitude') is not None:
                coordinates[place_id] = (location['latitude'], location['longitude'])
        missing_coordinates = place_ids - coordinates.keys()
        if missing_coordinates:
            rows = session.execute(select(PlaceRecord.place_id, PlaceRecord.latitude, PlaceRecord.longitude)
                .where(PlaceRecord.place_id.in_(missing_coordinates),
                       PlaceRecord.latitude.is_not(None), PlaceRecord.longitude.is_not(None)))
            coordinates.update({place_id: (latitude, longitude) for place_id, latitude, longitude in rows})
        details = TripWorkspaceDetails(
            destination=', '.join(dict.fromkeys(value for value in (
                destination.get('city'), destination.get('province'), destination.get('country')) if value)) or trip.title,
            travelers=adults + children if adults is not None and children is not None else None,
            budget_total_vnd=handoff.get('total_group_budget_vnd'),
            interests=preferences.get('interests') or [], pace=preferences.get('pace'),
            transport_modes=preferences.get('transport_modes') or [],
            constraints=[*(request.get('must_do') or []),
                         *(item['description'] for item in request.get('additional_constraints') or [])],
            place_coordinates=coordinates,
        )
    return TripItineraryView(itinerary=itinerary, place_names=names, details=details)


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
    row = RequestRepository(session, user).request(request_id, share=True)
    if row.graph_snapshot is not None:
        from ai.workflows.planning.workflow_state import STEPS, REFS
        run = WorkflowPersistence(session, user).load_graph(request_id, read_only=True)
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


@router.post('/requests/{request_id}/run', response_model=GraphRun)
def persist_run(request_id: UUID, body: RunInput, user: UUID = Depends(get_current_user_id),
                     session: Session = Depends(get_session),
                     graph: LangGraphOrchestrator = Depends(get_graph_orchestrator)):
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
    return asyncio.run(PlanTripService(graph).run(body.trip_request,
            current_date=datetime.now(ZoneInfo('Asia/Ho_Chi_Minh')).date(), previous=previous,
            answer_raw=body.answer_raw, answer=body.answer, trip_id=row.trip_id, request_id=request_id,
            workflow_id=request_id if previous else None, episode_id=body.episode_id,
            question_id=body.question_id, expected_transitions=body.expected_transitions)).run


@router.post('/requests/{request_id}/solve', response_model=GraphRun)
def solve_request(request_id: UUID, body: RouteData, user: UUID = Depends(get_current_user_id),
                  session: Session = Depends(get_session), graph: CatalogGraph = Depends(get_graph_orchestrator)):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    graph.persistence = WorkflowPersistence(session, user)
    row = graph.persistence.request(request_id)
    trip = WorkspaceRepository(session, user).accessible(row.trip_id, edit=True, owner_only=True)
    graph.persistence.request(request_id, lock=True)
    run = graph.persistence.load_graph(request_id)
    if run.interaction is not None:
        raise HTTPException(409, 'Resume this workflow through its chat conversation')
    data = planning_input(run, body)
    solved = asyncio.run(PlanTripService(graph).solve(run, data, datetime.now(ZoneInfo('Asia/Ho_Chi_Minh')).date()))
    if solved.state.status == 'completed' and 'activities' not in trip.workspace:
        trip.workspace_revision += 1
        session.flush()
    return solved


@router.get('/requests/{request_id}/run', response_model=GraphRun)
def get_run(request_id: UUID, user: UUID = Depends(get_current_user_id),
            session: Session = Depends(get_session)):
    return WorkflowPersistence(session, user).load_graph(request_id, read_only=True)


@router.get('/requests/{request_id}/planning-handoff', response_model=PlanningHandoff)
def get_planning_handoff(request_id: UUID, user: UUID = Depends(get_current_user_id),
                         session: Session = Depends(get_session)):
    run = WorkflowPersistence(session, user).load_graph(request_id, read_only=True)
    output = run.outputs.get("planning_input_builder")
    if not isinstance(output, PlanningHandoff) or run.state.artifacts.planning_input_id is None:
        raise HTTPException(409, 'Workflow has no current PlanningHandoff')
    return output


@router.get('/requests/{request_id}/result')
def get_result(request_id: UUID, user: UUID = Depends(get_current_user_id),
               session: Session = Depends(get_session)):
    run = WorkflowPersistence(session, user).load_graph(request_id, read_only=True)
    if run.state.status != 'completed' or run.final_result is None:
        raise HTTPException(409, 'Workflow has no accepted final result')
    return run.final_result
