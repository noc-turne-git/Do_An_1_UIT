"""Chat persistence for signed-in accounts and bounded anonymous sessions."""
import logging
from datetime import datetime, timedelta, timezone
from functools import partial
from uuid import UUID, uuid4
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from pydantic import UUID4, BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from app.api.auth import ChatPrincipal, get_chat_principal
from app.db.models import (AnonymousSessionRecord, MessageRecord, ConversationTurnRecord,
                           SupplementalOperationRecord, WorkflowRequestRecord, ConversationRecord,
                           TripRecord, ArtifactRecord)
from app.repositories.artifacts import ArtifactRepository
from app.db.session import get_session
from app.models.workspace import Input, ItineraryPresentation, Label, TripWorkspaceDetails
from app.services.conversations import ConversationRepository, ConversationWorkflowPersistence
from app.repositories.workflows import try_chat_turn_lock
from shared.contracts import CostRange, PriceStatus, TripRequest, AnswerHistory, Itinerary, PendingQuestion, SelectionPolicy
from ai.agents.recommendation.embeddings import warm_local_embedding
from ai.interface import GraphRun, empty_request, run_turn, StaleTurn
from ai.planning.cost_projection import project_itinerary_costs
from ai.planning.itinerary_analysis import ItineraryEvidence
from ai.workflows.planning.graph_workflow import PlanningOutcome
from ai.logging import log_execution, update_diagnostic_identity
from app.services.workflow_factory import get_graph_orchestrator
from ai.workflows.turns import TurnResult, check_reference
from ai.workflows.planning.travel_preference_suggestions import SuggestionAnswer, SuggestionCardView
from app.services.chat_preference_suggestions import ChatPreferenceSuggestions
from ai.workflows.destination.next_trip import NextTripOffer, NextTripAnswer
from app.repositories.profile_preferences import ProfilePreferences
from app.services.chat_next_trip import ChatNextTrip, OFFER as NEXT_TRIP_PROPOSAL, RESOLUTION as NEXT_TRIP_RESOLUTION
from ai.schemas.travel_preferences import ManagementAction, ManagementAnswer, ManagementCard
from ai.orchestration.response_router import preference_turn
from app.services.chat_travel_preferences import ChatTravelPreferences, CARD as PREF_CARD, RESOLUTION as PREF_RESOLUTION, PRIVATE_TURN as PREF_PRIVATE
from ai.schemas.favorite_places import FavoriteAnswer, FavoriteCard, ListFavorites
from ai.schemas.route_tools import EstimateRouteResult
from ai.schemas.destination_showcase import DestinationShowcase
from ai.schemas.search_tools import SearchPresentation
from ai.schemas.interaction_contracts import InteractionAnswer, InteractionQuestion
from ai.workflows.planning.planning_handoff import PlanningHandoff
from ai.workflows.planning.progress import PlanningStage, planning_progress
from app.core.logging import log_chat_turn
from app.services.chat_context import (
    load_destination_showcase, showcase_references,
    fill_itinerary_identities, itinerary_place_references, load_chat_memory, load_consultation, load_place_receipt,
    load_search_context, resume_context, stage_chat_memory, store_place_receipt,
)
from app.services.catalog_place_reader import get_catalog_place_reader
from app.services.place_identity_resolver import PlaceIdentityResolver
from app.services.chat_favorites import (CHOICES, CHOICES_SAVED_ONLY, PAGE, PRIVATE_TURN, PROPOSAL, RESOLUTION,
                                        ChatFavorites, chat_history_rows, latest_favorite_context)
from ai.agents.destination.timezone import timezone_or_none

logger = logging.getLogger(__name__)
router = APIRouter(prefix='/api/v1/chat', tags=['Chat'])
ANONYMOUS_SESSION_TTL = timedelta(days=30)

class SendMessage(BaseModel):
    model_config = ConfigDict(extra='forbid')
    conversation_id: UUID | None = None
    content: str = Field(min_length=1, max_length=10000)
    input_id: UUID = Field(default_factory=uuid4)
    workflow_id: UUID | None = None
    episode_id: UUID | None = None
    question_id: UUID | None = None
    answer: AnswerHistory | None = None
    destination_option_id: str | None = Field(default=None, min_length=1)
    planning_answer: InteractionAnswer | None = None
    favorite_answer: FavoriteAnswer | None = None
    travel_preference_action: ManagementAction | None = None
    travel_preference_answer: ManagementAnswer | None = None
    trip_preference_suggestion_answer: SuggestionAnswer | None = None
    next_trip_answer: NextTripAnswer | None = None
    expected_revision: int | None = Field(default=None, ge=0)
    expected_transitions: int | None = Field(default=None, ge=0)
    expected_input_revision: int | None = Field(default=None, ge=0)

    @model_validator(mode='after')
    def favorite_binding(self):
        if self.favorite_answer is not None and (
                self.conversation_id is None or self.expected_revision is None or any(value is not None for value in
                    (self.workflow_id, self.episode_id, self.question_id, self.answer, self.destination_option_id,
                     self.planning_answer, self.expected_transitions, self.expected_input_revision))):
            raise ValueError('Favorite confirmation requires its conversation and revision only')
        return self

    @model_validator(mode='after')
    def preference_binding(self):
        if self.travel_preference_action is not None or self.travel_preference_answer is not None:
            if (self.conversation_id is None or self.expected_revision is None
                or sum(value is not None for value in (self.travel_preference_action, self.travel_preference_answer)) != 1
                or any(value is not None for value in (self.workflow_id, self.episode_id, self.question_id, self.answer,
                    self.destination_option_id, self.planning_answer, self.favorite_answer, self.expected_transitions,
                    self.expected_input_revision))):
                raise ValueError('Preference interactions require their own conversation and revision')
        return self

    @model_validator(mode='after')
    def suggestion_binding(self):
        if self.trip_preference_suggestion_answer is not None and (self.conversation_id is None or self.expected_revision is None
                or any(value is not None for value in (self.favorite_answer, self.travel_preference_action, self.travel_preference_answer,
                    self.workflow_id, self.episode_id, self.question_id, self.answer, self.destination_option_id,
                    self.planning_answer, self.expected_transitions, self.expected_input_revision))):
            raise ValueError('Suggestion answer requires its conversation and revision')
        return self

    @model_validator(mode='after')
    def next_trip_binding(self):
        if self.next_trip_answer is not None and (self.conversation_id is None or self.expected_revision is None
            or any(value is not None for value in (self.favorite_answer, self.travel_preference_action, self.travel_preference_answer,
                self.trip_preference_suggestion_answer, self.workflow_id, self.episode_id, self.question_id, self.answer,
                self.destination_option_id, self.planning_answer, self.expected_transitions, self.expected_input_revision))):
            raise ValueError('Next trip answer requires its conversation and revision')
        return self

    @field_validator('content')
    @classmethod
    def strip_content(cls, value):
        value = value.strip()
        if not value:
            raise ValueError('Message must not be blank')
        return value

class MessageView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    message_id: UUID
    conversation_id: UUID
    role: str
    content: str
    created_at: datetime


class ItineraryBudgetDay(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    day: int
    day_total_cost: CostRange | None = None
    flexible_cost: CostRange | None = Field(default=None, exclude_if=lambda value: value is None)
    price_status: PriceStatus | None = None


class ItineraryBudgetView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    currency: str
    days: list[ItineraryBudgetDay]
    budget_cost_categories: list[str] | None = None
    accommodation_total: CostRange | None = Field(default=None, exclude_if=lambda value: value is None)
    accommodation_nights: int | None = Field(default=None, exclude_if=lambda value: value is None)
    accommodation_price_status: PriceStatus | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="before")
    @classmethod
    def project_costs(cls, value):
        if isinstance(value, Itinerary):
            value = value.model_dump()
        if not isinstance(value, dict):
            return value
        projection = project_itinerary_costs(value)
        if not projection:
            return value
        daily = projection.pop("daily_flexible_costs")
        return {**value, **projection, "days": [
            {**day, "flexible_cost": daily.get(day["day"], day.get("day_total_cost"))} for day in value["days"]
        ]}


class ChatAssistantView(MessageView):
    search_results: SearchPresentation | None = None
    destination_showcase: DestinationShowcase | None = None
    favorite_card: FavoriteCard | None = None
    travel_preferences_card: ManagementCard | None = None
    trip_preference_suggestion_card: SuggestionCardView | None = None
    next_trip_offer: NextTripOffer | None = None
    itinerary_id: UUID | None = None
    itinerary_display: str | None = None
    itinerary_budget: ItineraryBudgetView | None = None
    previous_trip_snapshot: TripRequest | None = None
    planning_turn: bool | None = None
    route_result: EstimateRouteResult | None = None


class HistoryMessageView(ChatAssistantView):
    trip_snapshot: TripRequest | None = None


class ChatTurnView(MessageView):
    saved_places_changed: bool = False
    travel_preferences_changed: bool = False
    assistant: ChatAssistantView
    trip_request: TripRequest | None = None
    trip_id: UUID | None = None
    trip_summary: MessageView | None = None
    parser_status: str
    missing_fields: list[str]
    error_code: str | None = None
    tool_status: str | None = None
    handoff_id: UUID | None = None
    input_id: UUID
    revision: int
    workflow_id: UUID | None = None
    episode_id: UUID | None = None
    workflow_status: str | None = None
    questions: list[PendingQuestion] = Field(default_factory=list)
    clarification_round: int = 0
    destination_round: int = 0
    remaining_destination_rounds: int = 0
    selection_policy: SelectionPolicy | None = None
    transitions: int | None = None
    input_revision: int | None = None
    phase: str | None = None
    readiness: str | None = None
    planning_outcome: PlanningOutcome | None = None
    itinerary: Itinerary | None = None
    itinerary_preview: ItineraryPresentation | None = Field(default=None, exclude_if=lambda value: value is None)
    itinerary_id: UUID | None = None
    saved_itinerary_id: UUID | None = None


def _itinerary_preview(run, itinerary: Itinerary, handoff: PlanningHandoff | None) -> ItineraryPresentation:
    place_ids = {activity.place_id for day in itinerary.days for activity in day.activities}
    place_ids.update(place_id for day in itinerary.days
                     for place_id in (day.start_location_id, day.end_location_id) if place_id)
    candidates = ([item.candidate for item in handoff.budget_evaluation.places] if handoff
                  else run.outputs.get("place_agent") or [])
    names = {}
    coordinates = {}
    for candidate in candidates:
        if candidate.place_id in place_ids:
            names[candidate.place_id] = candidate.name
            coordinates[candidate.place_id] = (candidate.location.latitude, candidate.location.longitude)
    if handoff:
        for place_id, point in handoff.endpoint_locations.items():
            if place_id in place_ids:
                coordinates[place_id] = (point.latitude, point.longitude)

    request = handoff.request if handoff else run.outputs["request_parser"]
    destination = request.destination
    travelers = request.travelers
    preferences = request.preferences
    return ItineraryPresentation(
        place_names=names,
        details=TripWorkspaceDetails(
            destination=", ".join(dict.fromkeys(value for value in (
                destination.city, destination.province, destination.country) if value)) or None,
            travelers=travelers.adults + travelers.children
            if travelers.adults is not None and travelers.children is not None else None,
            budget_total_vnd=handoff.total_group_budget_vnd if handoff else None,
            interests=preferences.interests or [], pace=preferences.pace,
            transport_modes=preferences.transport_modes or [],
            constraints=[*request.must_do, *(item.description for item in request.additional_constraints)],
            place_coordinates=coordinates,
        ),
        cost_breakdown=project_itinerary_costs(itinerary) or None,
    )


def _planning_projection(run):
    if run is None:
        return {}
    handoff = run.outputs.get("planning_input_builder")
    handoff = handoff if isinstance(handoff, PlanningHandoff) else None
    itinerary = run.final_result if run.planning_outcome == "completed" else None
    return {
        "input_revision": run.interaction.input_revision if run.interaction else None,
        "phase": run.interaction.phase if run.interaction else None,
        "readiness": handoff.readiness if handoff else None,
        "planning_outcome": run.planning_outcome,
        "itinerary": itinerary,
        "itinerary_preview": _itinerary_preview(run, itinerary, handoff) if itinerary is not None else None,
        "itinerary_id": run.state.artifacts.itinerary_id if run.planning_outcome == "completed" else None,
    }


def _itinerary_display(run) -> str | None:
    if run is not None and run.planning_outcome == "completed" and run.final_result is not None:
        explanation = run.outputs.get("explainer")
        if isinstance(explanation, str):
            return explanation
        return run.explanation
    return None


def _saved_trip_projection(session, conversation):
    if conversation.trip_id is None:
        return {}
    trip = session.get(TripRecord, conversation.trip_id)
    return {"trip_id": conversation.trip_id, "saved_itinerary_id": trip.saved_itinerary_id if trip else None}


def _planning_answer(body, run, question):
    typed = body.planning_answer
    if typed is None:
        if body.answer is not None and body.answer.kind == "planning_interaction":
            raise StaleTurn("Use the typed planning answer envelope")
        return body.answer
    if (body.answer is not None or body.expected_revision is None or body.workflow_id is None
        or body.episode_id is None or body.question_id != typed.question_id
        or run is None or run.interaction is None or question is None or question.kind != "planning_interaction"):
        raise StaleTurn("Planning response requires the active workflow, episode, question and conversation revision")
    if typed.expected_input_revision != run.interaction.input_revision:
        raise StaleTurn("Planning response uses an old input revision")
    try:
        typed.validate_for(InteractionQuestion.model_validate(question.interaction))
    except ValueError as exc:
        raise StaleTurn(str(exc)) from exc
    return AnswerHistory(
        answer_id=body.input_id, episode_id=question.episode_id, question_id=question.question_id,
        round=question.round, kind=question.kind, asked_fields=question.fields,
        question=question.question, answer_raw=body.content, resolved_fields=[], declared_unknown_fields=[],
        interaction=typed.model_dump(mode="json"),
    )


@router.post('/messages', response_model=ChatTurnView, status_code=201)
async def send_message(body: SendMessage, request: Request, principal: ChatPrincipal = Depends(get_chat_principal),
                 session: Session = Depends(get_session), graph=Depends(get_graph_orchestrator),
                 place_reader=Depends(get_catalog_place_reader),
                 x_chat_progress_id: UUID4 | None = Header(default=None)):
    from zoneinfo import ZoneInfo
    preference_interaction = body.travel_preference_action is not None or body.travel_preference_answer is not None
    next_trip_interaction = body.next_trip_answer is not None
    suggestion_interaction = body.trip_preference_suggestion_answer is not None
    management_interaction = body.favorite_answer is not None or preference_interaction
    if not management_interaction:
        warm_local_embedding(request.app.state.settings)
    if not management_interaction and isinstance(graph, partial):
        graph = graph()
    # Bind an existing conversation before its first database lookup so the
    # SQL-level trace includes the read/lock that loads it.
    if body.conversation_id is not None:
        update_diagnostic_identity(conversation_id=body.conversation_id)
    conversations = ConversationRepository(session, principal)
    # A synchronous lock wait would block the event loop that must finish the
    # other turn. A retry after commit still replays the original receipt.
    postgres = session.bind is not None and session.bind.dialect.name == 'postgresql'

    async def lock_conversation(conversation_id):
        # A competing turn can hold the row while awaiting the graph on this event loop.
        if postgres:
            return await run_in_threadpool(conversations.get, conversation_id, lock=True, nowait=True)
        return conversations.get(conversation_id, lock=True)

    if postgres:
        from sqlalchemy import text
        acquired = session.scalar(text('SELECT pg_try_advisory_xact_lock(:key)'),
                                  {'key': body.input_id.int % (2**63)})
        if not acquired:
            raise StaleTurn('This input is still being processed. Retry after the turn finishes')
    receipt = session.get(ConversationTurnRecord, body.input_id)
    resuming = receipt is not None
    optional_refs = ('planning_answer', 'expected_input_revision', 'destination_option_id', 'favorite_answer', 'travel_preference_action', 'travel_preference_answer', 'trip_preference_suggestion_answer', 'next_trip_answer')
    payload = body.model_dump(mode='json', exclude={name for name in optional_refs if getattr(body, name) is None})
    if resuming:
        conversation = await lock_conversation(receipt.conversation_id)
        if postgres:
            session.refresh(receipt)
        stored_input = {key: value for key, value in receipt.input_payload.items() if key != '_next_trip_resume'}
        if stored_input != payload:
            raise StaleTurn('Input identity was already used with different content')
        if receipt.response_payload is not None:
            replay = ChatTurnView.model_validate(receipt.response_payload)
            if (replay.assistant.travel_preferences_card or replay.assistant.trip_preference_suggestion_card or replay.assistant.next_trip_offer):
                if (not request.app.state.settings.chat_long_term_memory_enabled or not principal.is_authenticated
                        or ProfilePreferences(session, principal.user_id).read_subset(()) is None):
                    replay.assistant.travel_preferences_card = None
                    replay.assistant.trip_preference_suggestion_card = None
                    replay.assistant.next_trip_offer = None
            return replay
        if not (principal.is_authenticated and receipt.request_id == conversation.request_id and receipt.message_id):
            raise StaleTurn('Turn checkpoint is pending reconciliation; reload the conversation')
    else:
        conversation = (await lock_conversation(body.conversation_id)
                        if body.conversation_id else conversations.create())
        receipt = ConversationTurnRecord(input_id=body.input_id,
            conversation_id=conversation.conversation_id, input_payload=payload)
    is_new_conversation = not resuming and body.conversation_id is None
    update_diagnostic_identity(conversation_id=conversation.conversation_id,
                               workflow_id=conversation.request_id, trip_id=conversation.trip_id)
    session.info['diagnostic_identity'] = dict(
        conversation_id=str(conversation.conversation_id),
        run_id=request.state.diagnostic_run_id, request_id=request.state.request_id,
        workflow_id=str(conversation.request_id) if conversation.request_id else None,
        trip_id=str(conversation.trip_id) if conversation.trip_id else None)
    if is_new_conversation:
        # Creation precedes knowledge of its ID, so record the exact durable
        # result once the ID exists and subsequent events can correlate to it.
        log_execution(event_type='database.write', phase='flushed', step='chat.conversation',
            input={'operation': 'create_conversation', 'request_body': body.model_dump(mode='json')},
            result={'conversation_id': conversation.conversation_id,
                    'trip_id': conversation.trip_id, 'request_id': conversation.request_id,
                    'revision': conversation.revision})
    log_execution(event_type='chat.turn', phase='conversation_loaded', step='chat.send_message',
        input={'request_body': body.model_dump(mode='json'), 'conversation': {
            'conversation_id': conversation.conversation_id, 'trip_id': conversation.trip_id,
            'request_id': conversation.request_id, 'revision': conversation.revision,
            'trip_request': conversation.trip_request}}, result={'input_id': body.input_id, 'conversation_revision': conversation.revision,
                'previous_workflow_id': conversation.request_id, 'previous_trip_id': conversation.trip_id,
                'user_input': body.content, 'is_authenticated': principal.is_authenticated})
    if (not resuming and not management_interaction and not suggestion_interaction and not next_trip_interaction and body.expected_revision is not None
            and body.expected_revision != (conversation.revision or 0)):
        raise StaleTurn('Conversation changed; reload before submitting')
    pending = (session.scalar(select(ConversationTurnRecord).where(
        ConversationTurnRecord.conversation_id == conversation.conversation_id,
        ConversationTurnRecord.response_payload.is_(None))) if postgres else None)
    if not resuming and pending is not None:
        raise StaleTurn('A previous turn is still being reconciled')
    if postgres:
        # The request-scoped lock outlives supplemental checkpoint commits and
        # is released when the request transaction is committed or rolled back.
        def claim_active_turn():
            connection = session.info['chat_lock_connection']()
            return try_chat_turn_lock(connection, conversation.conversation_id)

        if not await run_in_threadpool(claim_active_turn):
            raise StaleTurn('A previous turn is still being processed')
    persistence = (ConversationWorkflowPersistence(session, principal.user_id, conversation, receipt)
                   if principal.is_authenticated else None)
    previous_run = None
    consultation = load_consultation(conversation)
    if persistence is not None and conversation.request_id:
        previous_run = await run_in_threadpool(persistence.load_for_chat)
    elif not principal.is_authenticated and conversation.guest_graph_snapshot and not consultation:
        previous_run = GraphRun.model_validate(conversation.guest_graph_snapshot)
    previous = previous_run.outputs.get('request_parser') if previous_run else None
    if previous is None:
        previous = TripRequest.model_validate(conversation.trip_request) if conversation.trip_request else empty_request()
    # On resume the graph can already include changes from this same turn.
    before_turn = previous.model_copy(deep=True) if not resuming else None
    previous_itinerary_id = previous_run.state.artifacts.itinerary_id if previous_run else None
    if resuming and not suggestion_interaction and not next_trip_interaction and (previous_run is None or previous_run.interaction is None):
        raise StaleTurn('Turn checkpoint is pending reconciliation; reload the conversation')
    if resuming and previous_run and previous_run.interaction and (batch := previous_run.interaction.pending_search) is not None:
        status = session.scalar(select(SupplementalOperationRecord.status).where(
            SupplementalOperationRecord.request_id == conversation.request_id,
            SupplementalOperationRecord.operation_id == batch.operation_id,
        ))
        if status != 'reserved':
            raise StaleTurn('Turn checkpoint is pending reconciliation; reload the conversation')
    if not resuming and not management_interaction and not suggestion_interaction and not next_trip_interaction and previous_run and previous_run.interaction:
        if body.expected_revision is None or (
            body.planning_answer is None and body.expected_input_revision != previous_run.interaction.input_revision
        ):
            raise StaleTurn("Planning workflow has changed; reload its current revisions")
    accepted_answer = None
    if not resuming and not management_interaction and not suggestion_interaction and not next_trip_interaction:
        active_question = check_reference(previous_run, consultation=consultation,
            workflow_id=body.workflow_id, episode_id=body.episode_id,
            question_id=body.question_id, answer=body.answer, expected_transitions=body.expected_transitions)
        if body.destination_option_id is not None and (
                body.answer or body.planning_answer or body.expected_revision is None
                or not active_question or active_question.kind != 'destination_choice'
                or not any(o.option_id == body.destination_option_id and o.city == body.content
                           for o in active_question.options)):
            raise StaleTurn('Destination selection requires the current question and option')
        accepted_answer = _planning_answer(body, previous_run, active_question)
    rows = chat_history_rows(session, conversation)
    history = [dict(role=row.role, content=row.content) for row in reversed(rows)]
    place_receipt = load_place_receipt(session, conversation, rows) if not resuming else None
    log_execution(event_type='database.read', phase='completed', step='chat.history',
                  input={'operation': 'recent_messages', 'conversation_id': conversation.conversation_id,
                         'limit': 12}, result={'operation': 'recent_messages', 'count': len(rows),
                          'messages': history, 'message_ids': [row.message_id for row in rows]})
    if resuming:
        message = session.get(MessageRecord, receipt.message_id)
    else:
        message = MessageRecord(message_id=uuid4(), conversation_id=conversation.conversation_id,
                                role='user', content=body.content, created_at=datetime.now(timezone.utc))
        session.add(message)
        session.flush()
        receipt.message_id = message.message_id
        if not conversation.title:
            conversation.title = body.content[:80]
        session.add(receipt)
        conversation.revision = (conversation.revision or 0) + 1
        session.flush()
    log_execution(event_type='database.write', phase='flushed', step='chat.user_message',
                  input={'operation': 'stage_user_message', 'message': {'message_id': message.message_id,
                         'conversation_id': message.conversation_id, 'role': message.role,
                         'content': message.content, 'created_at': message.created_at}}, result={'operation': 'stage_user_message', 'message_id': message.message_id,
                          'conversation_revision': conversation.revision, 'input_id': body.input_id})
    session.info['chat_message_id'] = str(message.message_id)
    logger.info('chat.message_staged conversation_id=%s message_id=%s characters=%s',
                conversation.conversation_id, message.message_id, len(body.content))
    timezone_info = timezone_or_none(previous.trip.timezone) or ZoneInfo('Asia/Ho_Chi_Minh')
    settings = request.app.state.settings
    favorites = ChatFavorites(session, principal.user_id, conversation,
                              enabled=settings.chat_long_term_memory_enabled)
    preferences = ChatTravelPreferences(session, principal.user_id, conversation, enabled=settings.chat_long_term_memory_enabled)
    suggestions = ChatPreferenceSuggestions(session, principal.user_id, conversation, enabled=settings.chat_long_term_memory_enabled,
        place_agent=getattr(getattr(graph, 'components', None), 'place_agent', None))
    next_trip = ChatNextTrip(session, principal.user_id, conversation, enabled=settings.chat_long_term_memory_enabled)
    next_trip_card = None
    suggestion_card = None
    if not management_interaction:
        graph.persistence = persistence
        graph.preference_offer = suggestions.offer if suggestions.enabled else None
        graph.child_ages_asked = bool(previous_run and previous_run.interaction
                                     and previous_run.interaction.child_ages_asked)
        if not graph.child_ages_asked and not is_new_conversation:
            graph.child_ages_asked = await run_in_threadpool(conversations.child_ages_asked, conversation)
        place_agent = getattr(getattr(graph, 'components', None), 'place_agent', None)
        if hasattr(place_agent, 'favorite_lookup'):
            place_agent.favorite_lookup = favorites.matching_ids if favorites.enabled else None
    active_progress = request.app.state.chat_progress
    progress_id = x_chat_progress_id if x_chat_progress_id not in active_progress else None

    def update_progress(stage: PlanningStage, trip_request: TripRequest | None) -> None:
        progress = {'stage': stage}
        if trip_request is not None:
            progress['trip_request'] = trip_request.model_dump(mode='json')
        active_progress[progress_id] = (principal, progress)

    if progress_id:
        active_progress[progress_id] = (principal, {'stage': None})
    try:
        with planning_progress(update_progress if progress_id else None):
            if body.favorite_answer is not None:
                card, changed, error = favorites.answer(body.favorite_answer, body.expected_revision)
                reply = {
                    'confirmed': 'Đã hoàn tất thao tác với địa điểm yêu thích.',
                    'cancelled': 'Đã hủy thao tác.',
                    'expired': 'Yêu cầu xác nhận đã hết hạn. Bạn có thể gửi lại yêu cầu.',
                    'conflict': 'Yêu cầu này không còn áp dụng được. Bạn có thể gửi lại yêu cầu.',
                }[card.status]
                if error == 'MEMORY_DISABLED':
                    reply = 'Bộ nhớ dài hạn đang tắt. Thao tác chưa được thực hiện.'
                turn = TurnResult(previous, reply=reply, error=error, run=previous_run, planning=False,
                                  consultation=consultation, tool_status=card.status.upper(), favorite_turn=True,
                                  favorite_card=card, saved_places_changed=changed)
            elif body.travel_preference_action is not None:
                outcome = preferences.action(body.travel_preference_action, body.expected_revision)
                turn = preference_turn(previous, previous_run, consultation, outcome)
            elif body.travel_preference_answer is not None:
                card, changed, error = preferences.answer(body.travel_preference_answer, body.expected_revision)
                turn = TurnResult(previous, run=previous_run, consultation=consultation, planning=False,
                    tool_status=card.status.upper(), error=error, travel_preferences_card=card,
                    travel_preferences_turn=True, travel_preferences_changed=changed,
                    reply={'confirmed': 'Đã lưu thay đổi sở thích.', 'cancelled': 'Đã hủy thao tác.',
                           'expired': 'Yêu cầu xác nhận đã hết hạn.', 'conflict': 'Sở thích đã thay đổi hoặc bộ nhớ đang tắt.',
                           'unchanged': 'Sở thích này đã được lưu.'}.get(card.status, 'Bạn có thể nhắn “Xem sở thích của tôi” để mở danh sách mới.'))
            elif next_trip_interaction:
                from ai.orchestration.context import TurnContext
                from ai.workflows.destination.consultation import consult
                from ai.agents.destination.agent import CatalogDestinationAgent, AreaRanking
                from ai.schemas.trip_tools import RecommendDestinationArgs
                from ai.workflows.request_updates import recommendation_request
                if resuming:
                    marker = receipt.input_payload.get('_next_trip_resume') or (conversation.guest_graph_snapshot or {}).get('next_trip_resume')
                    if marker is None or marker['input_id'] != str(body.input_id):
                        raise StaleTurn('Next trip checkpoint is not resumable')
                    next_trip_card = NextTripOffer.model_validate(marker['card'])
                    action, args = marker['action'], marker['args']
                else:
                    catalog = graph.components.destination_agent
                    available = await catalog.available_areas() if body.next_trip_answer.decision == 'continue' and isinstance(catalog, CatalogDestinationAgent) else None
                    previous, consultation, next_trip_card, action, args = next_trip.answer(previous, consultation,
                        body.next_trip_answer, body.expected_revision, datetime.now(timezone_info).date(), available=available)
                    conversation.trip_request = previous.model_dump(mode='json')
                    marker = {'input_id': str(body.input_id), 'card': next_trip_card.model_dump(mode='json'),
                              'action': action, 'args': args}
                    receipt.input_payload = {**receipt.input_payload, '_next_trip_resume': marker}
                    conversation.guest_graph_snapshot = {'destination_consultation': consultation.model_dump(mode='json'),
                                                         'next_trip_resume': marker}
                    session.commit()
                catalog = graph.components.destination_agent
                if resuming and previous_run is not None:
                    turn = await graph.run_turn(previous, previous=previous_run, current_date=datetime.now(timezone_info).date(),
                        workflow_id=previous_run.state.request_id)
                elif action == 'destination_recommendation' and isinstance(catalog, CatalogDestinationAgent):
                    context = TurnContext(content=body.content, history=[], correlation_id=request.state.request_id, seed=previous, consultation=consultation,
                        current_date=datetime.now(timezone_info).date(), conversation_id=str(conversation.conversation_id))
                    ranking = None
                    if next_trip_card.status != 'continued':
                        ranking = AreaRanking(ranked_areas=RecommendDestinationArgs.model_validate(args).ranked_areas) if 'ranked_areas' in args else None
                    turn = await consult(context, previous, 'none', catalog, await catalog.available_areas(), ranking=ranking)
                else:
                    if not previous.destination.city:
                        previous = recommendation_request(previous, current_date=datetime.now(timezone_info).date())
                    turn = await graph.run_turn(previous, current_date=datetime.now(timezone_info).date(),
                        consultation=consultation, trip_id=conversation.trip_id, request_id=conversation.request_id,
                        from_chat=True, requested_action=action, answer_raw=body.content)
                turn.planning_turn = bool(turn.run and turn.run.itinerary_requested)
            elif suggestion_interaction:
                if resuming:
                    suggestion_card = suggestions.resume(previous_run, body.input_id)
                    if suggestion_card is None:
                        raise StaleTurn('Suggestion checkpoint is not resumable')
                else:
                    updated, suggestion_card = suggestions.answer(previous_run, previous, body.trip_preference_suggestion_answer,
                        body.expected_revision, body.input_id, datetime.now(timezone_info).date())
                    staged = previous_run.model_copy(deep=True)
                    if updated != previous:
                        if staged.interaction:
                            graph._apply_request_edit(staged, updated)
                        else:
                            graph._invalidate(staged, 'constraint_planner')
                            graph._save(staged, 'request_parser', updated)
                    persistence.finish_graph(staged)
                    # Profile confirmation and request patch precede downstream work.
                    session.commit()
                    previous_run, previous = staged, staged.outputs['request_parser']
                turn = await graph.run_turn(previous, previous=previous_run,
                    current_date=datetime.now(timezone_info).date(), from_chat=True,
                    answer_raw='Travel preference confirmation' if previous_run.preference_offer_id is not None else None,
                    requested_action='itinerary_planning')
                turn.planning_turn = True
                suggestions.finish(turn.run, body.input_id)
            elif resuming or (accepted_answer and accepted_answer.interaction):
                turn = await graph.run_turn(previous, previous=previous_run,
                    current_date=datetime.now(timezone_info).date(),
                    workflow_id=previous_run.state.request_id if resuming else body.workflow_id,
                    episode_id=body.episode_id if not resuming else None,
                    question_id=body.question_id if not resuming else None,
                    answer=accepted_answer if not resuming else None,
                    expected_transitions=body.expected_transitions if not resuming else None)
                turn.planning_turn = bool(turn.run and turn.run.itinerary_requested)
            else:
                memory = (load_chat_memory(session, conversation, before=message.memory_seq)
                          if postgres and request.app.state.settings.chat_memory_enabled else None)
                place_refs = itinerary_place_references(previous_run)
                destination_showcase = load_destination_showcase(session, conversation)
                place_refs = (*showcase_references(destination_showcase), *place_refs)
                if place_reader is not None and place_refs:
                    place_refs = await fill_itinerary_identities(place_reader, place_refs)
                if place_receipt:
                    recent_places = place_receipt.recent_places or ([place_receipt.recent] if place_receipt.recent else [])
                    recent_ids = {ref.place_id for ref in recent_places}
                    cost_places = [fact.reference for fact in place_receipt.cost.places
                                   if fact.reference.place_id not in recent_ids] if place_receipt.cost else []
                    place_refs = (*place_receipt.choices, *recent_places, *cost_places, *place_refs)
                search_context = load_search_context(session, conversation)
                if search_context:
                    place_refs = (*search_context.results, *place_refs)
                favorite_context = {}
                if suggestions.enabled:
                    favorite_context['search_preferences'] = suggestions.search_interests
                if favorites.enabled:
                    favorite_context['favorite_adapter'] = favorites
                if preferences.enabled:
                    favorite_context['preference_adapter'] = preferences
                    if not active_question:
                        reference = preferences.reference_context(before=message.memory_seq)
                        if reference:
                            favorite_context['preference_reference'] = reference
                if next_trip.enabled:
                    favorite_context['next_trip_adapter'] = next_trip
                if favorites.enabled and not active_question and message.memory_seq is not None:
                    favorite_receipt = latest_favorite_context(session, conversation, before=message.memory_seq)
                    favorite_context['favorite_places'] = favorites.choice_context(favorite_receipt)
                    if PAGE in favorite_receipt and favorites.repo.allowed():
                        favorite_context['favorite_page'] = ListFavorites.model_validate(favorite_receipt[PAGE])
                turn = await run_turn(request.app.state.settings, graph=graph, previous=previous_run,
                    consultation=consultation, destination_option_id=body.destination_option_id,
                    trip_id=conversation.trip_id, request_id=conversation.request_id,
                    seed=previous, content=body.content, history=history, memory=memory,
                    trip_details=conversation.trip_details or {},
                    correlation_id=request.state.request_id, conversation_id=str(conversation.conversation_id),
                    current_date=datetime.now(timezone_info).date(),
                    workflow_id=body.workflow_id, episode_id=body.episode_id, question_id=body.question_id,
                    answer=accepted_answer or body.answer, expected_transitions=body.expected_transitions,
                    place_refs=place_refs, place_choice_fields=place_receipt.fields if place_receipt else None,
                    cost_context=place_receipt.cost if place_receipt else None,
                    search_context=search_context,
                    destination_showcase=destination_showcase,
                    earlier_itinerary=(partial(_earlier_itinerary_evidence, session, conversation.conversation_id)
                                       if postgres else None),
                    place_reader=place_reader,
                    place_resolver=PlaceIdentityResolver(place_reader) if place_reader is not None else None,
                    **favorite_context)
    finally:
        if progress_id:
            active_progress.pop(progress_id, None)
    if resuming and turn.run and turn.run.interaction and turn.run.interaction.pending_search is not None:
        raise StaleTurn('Turn checkpoint is pending reconciliation; reload the conversation')
    if postgres and turn.run is not None and turn.run.interaction is not None:
        session.refresh(receipt)
        if receipt.response_payload is not None:
            return ChatTurnView.model_validate(receipt.response_payload)
    update_diagnostic_identity(workflow_id=turn.run.state.request_id if turn.run else None,
                               trip_id=turn.run.state.trip_id if turn.run else None)
    # The SQLAlchemy dependency commits after this handler returns. Preserve
    # trace identity in session.info so that commit/rollback remains attached to
    # this exact run instead of only the long-lived conversation/workflow.
    session.info['diagnostic_identity'] = dict(
        conversation_id=str(conversation.conversation_id), run_id=getattr(turn, 'diagnostic_run_id', None)
        or request.state.diagnostic_run_id,
        workflow_id=str(turn.run.state.request_id) if turn.run else None,
        trip_id=str(turn.run.state.trip_id) if turn.run else (str(conversation.trip_id) if conversation.trip_id else None),
        request_id=request.state.request_id)
    parsed, reply, error = turn.request or previous, turn.reply, turn.error
    if turn.place_lookup is not None:
        consultation = turn.consultation or consultation
    elif turn.run is None and (turn.consultation or consultation):
        consultation = turn.consultation or consultation
        conversation.trip_request = parsed.model_dump(mode='json')
        conversation.guest_graph_snapshot = {'destination_consultation': consultation.model_dump(mode='json')}
    elif not principal.is_authenticated:
        # Reuse the graph snapshot for guest dialogue without account-owned rows.
        conversation.trip_request = parsed.model_dump(mode='json')
        conversation.guest_graph_snapshot = turn.run.model_dump(mode='json') if turn.run else None
    assistant = MessageRecord(message_id=uuid4(), conversation_id=conversation.conversation_id,
                              role='assistant', content=reply or 'Đã ghi nhận.', created_at=datetime.now(timezone.utc))
    session.add(assistant)
    session.flush()
    # Guest identities refer to the conversation snapshot; account-owned
    # workflow and trip tables are still untouched.
    run = turn.run
    if run:
        consultation = None
    episode = run.state.destination_episode if run else None
    offer = consultation.question if consultation else None
    assistant_view = ChatAssistantView.model_validate(assistant)
    assistant_view.previous_trip_snapshot = before_turn
    assistant_view.planning_turn = turn.planning_turn
    assistant_view.favorite_card = turn.favorite_card
    assistant_view.travel_preferences_card = turn.travel_preferences_card if turn.error != 'MEMORY_DISABLED' else None
    assistant_view.trip_preference_suggestion_card = SuggestionCardView.from_card(suggestion_card or suggestions.card) if suggestion_card or suggestions.card else None
    assistant_view.next_trip_offer = next_trip_card or turn.next_trip_offer
    assistant_view.route_result = turn.route_result
    assistant_view.destination_showcase = turn.destination_showcase
    assistant_view.search_results = turn.search_results
    if ((turn.planning or turn.itinerary_card) and run is not None and run.planning_outcome == "completed"
            and run.final_result is not None):
        itinerary_id = run.state.artifacts.itinerary_id
        # A saved schedule is shown again only when this turn read it for the user.
        if itinerary_id is not None and (itinerary_id != previous_itinerary_id or turn.itinerary_card):
            assistant_view.itinerary_id = itinerary_id
            assistant_view.itinerary_display = _itinerary_display(run)
            assistant_view.itinerary_budget = ItineraryBudgetView.model_validate(run.final_result)
    response = ChatTurnView(**MessageView.model_validate(message).model_dump(),
        assistant=assistant_view, saved_places_changed=turn.saved_places_changed, travel_preferences_changed=turn.travel_preferences_changed, parser_status=parsed.meta.parser_status or 'clarifying',
        trip_request=parsed,
        missing_fields=parsed.missing_fields, error_code=error, input_id=body.input_id,
        tool_status=turn.tool_status, handoff_id=turn.handoff_id if principal.is_authenticated else None,
        revision=conversation.revision, workflow_id=run.state.request_id if run else None,
        episode_id=episode.episode_id if episode else consultation.episode_id if consultation else None,
        workflow_status=run.state.status if run else None,
        questions=run.pending_questions if run else [offer] if offer else [], transitions=run.transitions if run else None,
        clarification_round=run.state.clarification_round if run else 0,
        destination_round=episode.destination_round if episode else offer.round if offer else 0,
        remaining_destination_rounds=max(0, episode.max_destination_rounds - episode.destination_round) if episode else 0,
        selection_policy=SelectionPolicy.model_validate(episode.model_dump(include=set(SelectionPolicy.model_fields))) if episode else None,
        **_planning_projection(run), **_saved_trip_projection(session, conversation))
    receipt.response_payload = store_place_receipt(response.model_dump(mode='json'), conversation,
        assistant.message_id, turn.place_lookup, place_receipt, memory_catalog_evidence=turn.memory_catalog_evidence)
    if turn.favorite_turn:
        favorite_payload = {PRIVATE_TURN: True}
        if turn.favorite_proposal:
            favorite_payload[PROPOSAL] = turn.favorite_proposal.model_dump(mode='json')
        if turn.favorite_choices:
            favorite_payload[CHOICES] = [item.model_dump(mode='json') for item in turn.favorite_choices]
            favorite_payload[CHOICES_SAVED_ONLY] = turn.favorite_choices_saved_only
        if turn.favorite_page:
            favorite_payload[PAGE] = turn.favorite_page.model_dump(mode='json')
        receipt.response_payload = dict(receipt.response_payload, **favorite_payload)
    if next_trip.proposal:
        receipt.response_payload = {**receipt.response_payload, NEXT_TRIP_PROPOSAL: next_trip.proposal}
    if next_trip_interaction and '_next_trip_resume' in receipt.input_payload:
        receipt.input_payload = {key: value for key, value in receipt.input_payload.items() if key != '_next_trip_resume'}
    if turn.travel_preferences_turn:
        receipt.response_payload = {**receipt.response_payload, PREF_PRIVATE: True}
        if turn.travel_preferences_card:
            receipt.response_payload = {**receipt.response_payload, PREF_CARD: turn.travel_preferences_card.model_dump(mode='json')}
    session.flush()
    if turn.memory_update is not None:
        stage_chat_memory(session, conversation, turn.memory_update)
    log_execution(event_type='chat.turn', phase='response_staged', step='chat.send_message', result={
        'parser_status': response.parser_status, 'workflow_status': response.workflow_status,
        'error_code': response.error_code, 'revision': response.revision,
        'assistant_message_id': assistant.message_id,
        'workflow_id': response.workflow_id, 'episode_id': response.episode_id,
        'question_ids': [question.question_id for question in response.questions],
        'response': response, 'assistant_message': MessageView.model_validate(assistant),
    })
    log_chat_turn(request_id=request.state.request_id, conversation_id=conversation.conversation_id,
                    message_id=message.message_id, trip_request=parsed, error_code=error, trip_id=conversation.trip_id,
                    run_id=getattr(turn, 'diagnostic_run_id', None),
                    workflow_id=turn.run.state.request_id if turn.run else None)
    if preference_interaction or turn.travel_preferences_changed:
        session.commit()
    if body.favorite_answer is not None:
        session.commit()
        log_execution(step='chat.favorites', event_type='favorite.answer', phase='committed',
                      result={'status': turn.tool_status, 'changed': turn.saved_places_changed})
    return response

@router.get('/progress')
async def chat_progress(request: Request, response: Response, x_chat_progress_id: UUID4 = Header(),
                        principal: ChatPrincipal = Depends(get_chat_principal)):
    response.headers['Cache-Control'] = 'no-store'
    active = request.app.state.chat_progress.get(x_chat_progress_id)
    if active is not None and active[0] == principal:
        return active[1]
    return {'stage': None}


@router.get('/conversations/{conversation_id}/messages', response_model=list[HistoryMessageView])
def list_messages(conversation_id: UUID, limit: int = Query(default=100, ge=1, le=100),
                  offset: int = Query(default=0, ge=0),
                  principal: ChatPrincipal = Depends(get_chat_principal), session: Session = Depends(get_session)):
    conversation = ConversationRepository(session, principal).get(conversation_id)
    # Card actions use a message for the turn receipt, but are not user-authored chat text.
    preference_card_input = select(ConversationTurnRecord.input_id).where(
        ConversationTurnRecord.conversation_id == conversation_id,
        ConversationTurnRecord.message_id == MessageRecord.message_id,
        or_(ConversationTurnRecord.input_payload['travel_preference_action'].astext.is_not(None),
            ConversationTurnRecord.input_payload['travel_preference_answer'].astext.is_not(None)),
    ).exists()
    rows = list(session.scalars(select(MessageRecord).where(
        MessageRecord.conversation_id == conversation_id,
        or_(MessageRecord.role != 'user', ~preference_card_input),
    )
        .order_by(MessageRecord.created_at.desc(), MessageRecord.message_id.desc()).offset(offset).limit(limit)))
    assistant_ids = [str(row.message_id) for row in rows if row.role == 'assistant']
    snapshots = {}
    legacy_summaries = {}
    if assistant_ids:
        payload = ConversationTurnRecord.response_payload
        snapshot = payload['trip_request']
        itinerary_id = payload['itinerary_id'].astext
        assistant = payload['assistant']
        message_itinerary_id = assistant['itinerary_id'].astext
        has_message_itinerary = assistant.has_key('itinerary_id')
        legacy_summary_id = payload['trip_summary']['message_id'].astext
        order = (MessageRecord.created_at, MessageRecord.message_id)
        turns = select(
            assistant['message_id'].astext.label('assistant_id'),
            assistant['itinerary_display'].astext.label('itinerary_display'),
            message_itinerary_id.label('message_itinerary_id'),
            has_message_itinerary.label('has_message_itinerary'),
            case((assistant['itinerary_budget'].astext.is_not(None), assistant['itinerary_budget']),
                 (or_(message_itinerary_id.is_not(None), legacy_summary_id.is_not(None),
                      ~has_message_itinerary & itinerary_id.is_not(None)), payload['itinerary']))
                .label('itinerary_budget_source'),
            payload['assistant']['previous_trip_snapshot'].astext.label('turn_baseline'),
            assistant['planning_turn'].as_boolean().label('planning_turn'),
            assistant['favorite_card'].label('favorite_card'),
            assistant['route_result'].label('route_result'),
            assistant['destination_showcase'].label('destination_showcase'),
            assistant['search_results'].label('search_results'),
            payload[RESOLUTION].label('favorite_resolution'),
            payload[PREF_CARD].label('preference_card'),
            payload[PREF_RESOLUTION].label('preference_resolution'),
            assistant['trip_preference_suggestion_card'].label('suggestion_card'),
            payload['_trip_preference_suggestion_resolution'].label('suggestion_resolution'),
            assistant['next_trip_offer'].label('next_trip_offer'),
            payload[NEXT_TRIP_RESOLUTION].label('next_trip_resolution'),
            payload['tool_status'].astext.label('tool_status'),
            legacy_summary_id.label('legacy_summary_id'),
            payload['trip_summary']['content'].astext.label('legacy_summary_content'),
            itinerary_id.label('legacy_itinerary_id'),
            func.row_number().over(partition_by=itinerary_id, order_by=order).label('itinerary_turn'),
            snapshot.label('trip_snapshot'),
            func.lag(snapshot, type_=snapshot.type).over(order_by=order)
                .label('previous_trip_snapshot'),
        ).join(MessageRecord, MessageRecord.message_id == ConversationTurnRecord.message_id).where(
            ConversationTurnRecord.conversation_id == conversation_id, snapshot.astext.is_not(None),
        ).subquery()
        # Filter after LAG so a page can compare its first snapshot to an earlier turn.
        for turn in session.execute(select(turns).where(or_(turns.c.assistant_id.in_(assistant_ids),
                                                             turns.c.legacy_summary_id.in_(assistant_ids)))):
            snapshots[turn.assistant_id] = turn
            if turn.legacy_summary_id and (turn.itinerary_display is None
                                          or turn.itinerary_display == turn.legacy_summary_content):
                legacy_summaries[turn.legacy_summary_id] = turn
    messages = []
    first_snapshot = True
    preferences = ChatTravelPreferences(session, principal.user_id, conversation, enabled=True)
    preference_allowed = None
    for row in reversed(rows):
        turn = snapshots.get(str(row.message_id))
        message = HistoryMessageView.model_validate(row)
        summary_turn = legacy_summaries.get(str(row.message_id))
        if summary_turn is not None:
            summary_itinerary_id = summary_turn.message_itinerary_id or summary_turn.legacy_itinerary_id
            if summary_itinerary_id is not None:
                message.itinerary_id = UUID(summary_itinerary_id)
            if summary_turn.itinerary_budget_source is not None:
                message.itinerary_budget = ItineraryBudgetView.model_validate(summary_turn.itinerary_budget_source)
        if turn is not None:
            message.trip_snapshot = TripRequest.model_validate(turn.trip_snapshot)
            message.planning_turn = turn.planning_turn
            search_results = getattr(turn, 'search_results', None)
            if search_results is not None:
                message.search_results = SearchPresentation.model_validate(search_results)
            showcase = getattr(turn, 'destination_showcase', None)
            if showcase is not None:
                message.destination_showcase = DestinationShowcase.model_validate(showcase)
            route_result = getattr(turn, 'route_result', None)
            if route_result is not None:
                message.route_result = EstimateRouteResult.model_validate(route_result)
            if turn.favorite_card is not None:
                card = FavoriteCard.model_validate(turn.favorite_resolution or turn.favorite_card)
                if card.status == 'pending':
                    if card.expires_at <= datetime.now(timezone.utc):
                        card.status = 'expired'
                    elif card.revision != conversation.revision:
                        card.status = 'conflict'
                message.favorite_card = card
            if turn.preference_card is not None:
                if preference_allowed is None:
                    preference_allowed = preferences.row() is not None
                if preference_allowed:
                    card = ManagementCard.model_validate(turn.preference_resolution or turn.preference_card)
                    if card.status == 'pending' and card.expires_at <= datetime.now(timezone.utc):
                        card.status = 'expired'
                    elif card.status == 'pending' and card.revision != conversation.revision:
                        card.status = 'conflict'
                    message.travel_preferences_card = card
            if turn.suggestion_card is not None and preference_allowed is None:
                preference_allowed = preferences.row() is not None
            if turn.suggestion_card is not None and preference_allowed:
                card = SuggestionCardView.model_validate(turn.suggestion_resolution or turn.suggestion_card)
                if card.status == 'pending' and card.expires_at <= datetime.now(timezone.utc):
                    card.status = 'expired'
                elif card.status == 'pending' and card.revision != conversation.revision:
                    card.status = 'stale'
                message.trip_preference_suggestion_card = card
            if turn.next_trip_offer is not None and preference_allowed is None:
                preference_allowed = preferences.row() is not None
            if turn.next_trip_offer is not None and preference_allowed:
                card = NextTripOffer.model_validate(turn.next_trip_resolution or turn.next_trip_offer)
                if card.status == 'pending' and card.expires_at <= datetime.now(timezone.utc):
                    card.status = 'expired'
                elif card.status == 'pending' and card.revision != conversation.revision:
                    card.status = 'stale'
                message.next_trip_offer = card
            itinerary_id = turn.message_itinerary_id
            legacy_summary_has_itinerary = turn.legacy_summary_id and (
                turn.itinerary_display is None or turn.itinerary_display == turn.legacy_summary_content)
            if (not turn.has_message_itinerary and turn.itinerary_turn == 1
                    and turn.tool_status not in {'FOUND', 'NOT_FOUND', 'NEEDS_CHOICE'}):
                itinerary_id = turn.legacy_itinerary_id
            if itinerary_id is not None and not legacy_summary_has_itinerary:
                message.itinerary_id = UUID(itinerary_id)
                message.itinerary_display = turn.itinerary_display
                if turn.itinerary_budget_source is not None:
                    message.itinerary_budget = ItineraryBudgetView.model_validate(turn.itinerary_budget_source)
            if turn.turn_baseline is not None:
                message.previous_trip_snapshot = TripRequest.model_validate_json(turn.turn_baseline)
            elif turn.tool_status in {'FOUND', 'NOT_FOUND', 'NEEDS_CHOICE'}:
                # These legacy receipt statuses only come from a read-only place lookup.
                message.previous_trip_snapshot = message.trip_snapshot
            elif first_snapshot and turn.previous_trip_snapshot is not None:
                message.previous_trip_snapshot = TripRequest.model_validate(turn.previous_trip_snapshot)
            first_snapshot = False
        messages.append(message)
    return messages


class ChatTripDetails(Input):
    destination: Label | None = None
    when: Label | None = None
    travelers: int | None = Field(default=None, strict=True, ge=1, le=100)
    budget: Label | None = None


class TurnReferences(BaseModel):
    expected_revision: int
    expected_input_revision: int | None = Field(default=None, exclude_if=lambda value: value is None)
    workflow_id: UUID | None = None
    expected_transitions: int | None = None
    episode_id: UUID | None = None
    question_id: UUID | None = None


class ConversationView(BaseModel):
    turn_context: TurnReferences | None = None
    trip_details: dict = Field(default_factory=dict)
    model_config = ConfigDict(from_attributes=True)
    conversation_id: UUID
    title: str | None = None
    trip_id: UUID | None
    request_id: UUID | None
    trip_request: dict | None
    active_episode_id: UUID | None = None
    revision: int = 0

    @field_validator('trip_request', mode='before')
    @classmethod
    def normalize_trip_request(cls, value):
        return TripRequest.model_validate(value).model_dump(mode='json') if value is not None else None

    @field_validator('revision', mode='before')
    @classmethod
    def default_revision(cls, value):
        return value or 0


class CompletedItineraryView(BaseModel):
    itinerary: Itinerary
    itinerary_preview: ItineraryPresentation | None = None
    itinerary_id: UUID


class ChatCheckpointView(BaseModel):
    revision: int
    trip_request: TripRequest | None = None
    workflow_id: UUID | None = None
    episode_id: UUID | None = None
    transitions: int | None = None
    questions: list[PendingQuestion] = Field(default_factory=list)
    input_revision: int | None = None
    phase: str | None = None
    readiness: str | None = None
    planning_outcome: PlanningOutcome | None = None
    itinerary: Itinerary | None = None
    itinerary_preview: ItineraryPresentation | None = Field(default=None, exclude_if=lambda value: value is None)
    itinerary_id: UUID | None = None
    itinerary_display: str | None = None
    saved_itinerary_id: UUID | None = None
    trip_id: UUID | None = None
    # Display only: set when the current run has no completed itinerary of its own.
    latest_itinerary: CompletedItineraryView | None = Field(default=None, exclude_if=lambda value: value is None)


def _latest_completed_itinerary(session, conversation_id):
    """The newest itinerary this conversation completed, read from its own turn receipts."""
    payload = ConversationTurnRecord.response_payload
    row = session.execute(select(payload['itinerary'], payload['itinerary_preview'], payload['itinerary_id'])
        .join(MessageRecord, MessageRecord.message_id == ConversationTurnRecord.message_id)
        .where(ConversationTurnRecord.conversation_id == conversation_id,
               payload['planning_outcome'].astext == 'completed',
               payload['itinerary_id'].astext.is_not(None),
               func.jsonb_typeof(payload['itinerary']) == 'object')
        .order_by(MessageRecord.memory_seq.desc()).limit(1)).first()
    return CompletedItineraryView(itinerary=row[0], itinerary_preview=row[1], itinerary_id=row[2]) if row else None


def _displayed_itinerary_source(session, principal, conversation):
    """Return (itinerary_id, TripRequest that produced it) for the itinerary the checkpoint displays."""
    from app.services.persistence import WorkflowPersistence
    persistence = WorkflowPersistence(session, principal.user_id)
    if conversation.request_id is not None and persistence.request(conversation.request_id).graph_snapshot is not None:
        run = persistence.load_graph(conversation.request_id, read_only=True)
        if run.planning_outcome == 'completed' and run.final_result is not None:
            return run.state.artifacts.itinerary_id, run.outputs['request_parser']
    latest = _latest_completed_itinerary(session, conversation.conversation_id)
    if latest is None:
        return None, None
    return latest.itinerary_id, _itinerary_request(session, conversation.conversation_id, latest.itinerary_id)


def _itinerary_request(session, conversation_id, itinerary_id):
    # Later turns may already carry an edited request, so read the turn that first returned this version.
    payload = ConversationTurnRecord.response_payload
    request = session.scalar(select(payload['trip_request'])
        .join(MessageRecord, MessageRecord.message_id == ConversationTurnRecord.message_id)
        .where(ConversationTurnRecord.conversation_id == conversation_id,
               payload['planning_outcome'].astext == 'completed',
               payload['itinerary_id'].astext == str(itinerary_id))
        .order_by(MessageRecord.memory_seq).limit(1))
    return TripRequest.model_validate(request)


def _earlier_itinerary_evidence(session, conversation_id):
    """What turn receipts still hold about the itinerary shown while a newer plan is unfinished."""
    latest = _latest_completed_itinerary(session, conversation_id)
    if latest is None:
        return None
    preview = latest.itinerary_preview
    return ItineraryEvidence(itinerary=latest.itinerary, itinerary_id=str(latest.itinerary_id), source='history',
        names=dict(preview.place_names) if preview else {},
        request=_itinerary_request(session, conversation_id, latest.itinerary_id),
        budget_vnd=preview.details.budget_total_vnd if preview and preview.details else None)


@router.get('/conversations/{conversation_id}/checkpoint', response_model=ChatCheckpointView)
def current_checkpoint(conversation_id: UUID, principal: ChatPrincipal = Depends(get_chat_principal),
                       session: Session = Depends(get_session)):
    conversation = ConversationRepository(session, principal).get(conversation_id, share=principal.is_authenticated)
    return _displayed_checkpoint(session, principal, conversation)


def _displayed_checkpoint(session, principal, conversation):
    view = _checkpoint_view(session, principal, conversation)
    if view.itinerary is None:
        view.latest_itinerary = _latest_completed_itinerary(session, conversation.conversation_id)
    return view


def _checkpoint_view(session, principal, conversation):
    trip_request = conversation.trip_request
    consultation = load_consultation(conversation)
    if consultation:
        return ChatCheckpointView(
            revision=conversation.revision,
            trip_request=trip_request,
            episode_id=consultation.episode_id,
            questions=[consultation.question] if consultation.question else [],
            trip_id=conversation.trip_id,
        )
    if not principal.is_authenticated:
        run = GraphRun.model_validate(conversation.guest_graph_snapshot) if conversation.guest_graph_snapshot else None
        return ChatCheckpointView(revision=conversation.revision, trip_request=trip_request,
            workflow_id=run.state.request_id if run else None,
            episode_id=run.state.destination_episode.episode_id if run and run.state.destination_episode else None,
            transitions=run.transitions if run else None,
            questions=run.pending_questions if run else [], itinerary_display=_itinerary_display(run),
            **_planning_projection(run))
    if conversation.request_id is None:
        return ChatCheckpointView(revision=conversation.revision, trip_request=trip_request)
    from app.services.persistence import WorkflowPersistence

    persistence = WorkflowPersistence(session, principal.user_id)
    if persistence.request(conversation.request_id).graph_snapshot is None:
        return ChatCheckpointView(revision=conversation.revision, trip_request=trip_request)
    run = persistence.load_graph(conversation.request_id, read_only=True)
    return ChatCheckpointView(
        revision=conversation.revision, trip_request=trip_request, workflow_id=run.state.request_id,
        episode_id=conversation.active_episode_id, transitions=run.transitions,
        questions=run.pending_questions, itinerary_display=_itinerary_display(run), **_planning_projection(run),
        **_saved_trip_projection(session, conversation),
    )


class ConversationListItem(BaseModel):
    conversation_id: UUID
    title: str
    trip_id: UUID | None = None
    trip_title: str | None = None
    saved_itinerary_id: UUID | None = None
    start_date: str | None = None
    end_date: str | None = None
    updated_at: datetime | None = None
    request_id: UUID | None = None


@router.get('/conversations', response_model=list[ConversationListItem])
def list_conversations(trip_id: UUID | None = None, limit: int = Query(default=50, ge=1, le=100),
                       offset: int = Query(default=0, ge=0), principal: ChatPrincipal = Depends(get_chat_principal),
                       session: Session = Depends(get_session)):
    if trip_id is not None and not principal.is_authenticated:
        raise HTTPException(404, 'Trip not found')
    repo = ConversationRepository(session, principal)
    first_message = (select(MessageRecord.content)
        .where(MessageRecord.conversation_id == ConversationRecord.conversation_id, MessageRecord.role == 'user')
        .order_by(MessageRecord.created_at, MessageRecord.message_id).limit(1).scalar_subquery())
    last_message = (select(MessageRecord.created_at)
        .where(MessageRecord.conversation_id == ConversationRecord.conversation_id)
        .order_by(MessageRecord.created_at.desc()).limit(1).scalar_subquery())
    saved_payload = (select(ArtifactRecord.payload)
        .join(WorkflowRequestRecord, ArtifactRecord.request_id == WorkflowRequestRecord.request_id)
        .where(ArtifactRecord.artifact_id == TripRecord.saved_itinerary_id,
               WorkflowRequestRecord.trip_id == TripRecord.trip_id,
               ArtifactRecord.artifact_type == 'itinerary').scalar_subquery())
    query = (select(ConversationRecord.conversation_id, ConversationRecord.title, first_message,
                                  TripRecord.trip_id, TripRecord.title, TripRecord.saved_itinerary_id, saved_payload,
                                  ConversationRecord.updated_at, ConversationRecord.request_id)
        .outerjoin(TripRecord, ConversationRecord.trip_id == TripRecord.trip_id)
        .where(repo._owner_clause()))
    if trip_id is not None:
        repo.trip(trip_id)
        query = query.where(ConversationRecord.trip_id == trip_id)
    rows = session.execute(query.order_by(func.coalesce(last_message, ConversationRecord.created_at).desc(),
        ConversationRecord.conversation_id).offset(offset).limit(limit))
    items = []
    for conversation_id, chat_title, message, trip_id, title, saved_id, itinerary, updated_at, request_id in rows:
        days = itinerary.get('days', []) if itinerary else []
        items.append(ConversationListItem(
            conversation_id=conversation_id, title=chat_title or (message[:80] if message else 'New chat'),
            trip_id=trip_id, trip_title=title,
            saved_itinerary_id=saved_id if itinerary else None, updated_at=updated_at, request_id=request_id,
            start_date=days[0]['date'] if days else None, end_date=days[-1]['date'] if days else None))
    return items


class SaveTripInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    itinerary_id: UUID
    expected_revision: int = Field(ge=0)


@router.post('/conversations/{conversation_id}/save-trip', response_model=ChatCheckpointView)
def save_conversation_trip(conversation_id: UUID, body: SaveTripInput,
                           principal: ChatPrincipal = Depends(get_chat_principal),
                           session: Session = Depends(get_session)):
    if not principal.is_authenticated:
        raise HTTPException(401, 'Sign in to save a trip')
    conversation = ConversationRepository(session, principal).get(conversation_id, lock=True)
    if conversation.revision != body.expected_revision or conversation.trip_id is None:
        raise StaleTurn('The itinerary has changed. Reload the conversation before saving.')
    displayed_id, request = _displayed_itinerary_source(session, principal, conversation)
    if displayed_id != body.itinerary_id:
        raise StaleTurn('The itinerary is no longer available to save.')
    repo = ArtifactRepository(session, principal.user_id)
    accepted = repo.accepted_itinerary_for_trip(conversation.trip_id, artifact_id=body.itinerary_id)
    if accepted is None:
        raise StaleTurn('The itinerary has not passed validation.')
    days = Itinerary.model_validate(accepted[0].payload).days
    if not days:
        raise StaleTurn('The itinerary is no longer available to save.')
    from app.repositories.workspace import WorkspaceRepository
    trip = WorkspaceRepository(session, principal.user_id).accessible(conversation.trip_id, edit=True, owner_only=True)
    if trip.saved_itinerary_id != body.itinerary_id:
        if 'activities' not in trip.workspace:
            trip.workspace_revision += 1
        if not trip.title or (trip.is_chat_draft and trip.title == trip.destination):
            trip.title = request.destination.city or trip.title
        trip.is_chat_draft = False
        trip.saved_itinerary_id = body.itinerary_id
        trip.start_date = days[0].date
        trip.end_date = days[-1].date
        trip.destination = request.destination.city
        trip.budget = request.budget.amount
        trip.currency = request.budget.currency
    session.flush()
    return _displayed_checkpoint(session, principal, conversation)


@router.get('/conversations/{conversation_id}/workflows')
def list_workflows(conversation_id: UUID, principal: ChatPrincipal = Depends(get_chat_principal),
                   session: Session = Depends(get_session)):
    conversation = ConversationRepository(session, principal).get(conversation_id)
    if conversation.trip_id is None or not principal.is_authenticated:
        return []
    history = select(ConversationTurnRecord.request_id).where(
        ConversationTurnRecord.conversation_id == conversation_id)
    return [dict(workflow_id=row.request_id, episode_id=row.active_episode_id, status=row.status)
            for row in session.scalars(select(WorkflowRequestRecord).where(
                WorkflowRequestRecord.trip_id == conversation.trip_id,
                (WorkflowRequestRecord.request_id == conversation.request_id) |
                WorkflowRequestRecord.request_id.in_(history)).order_by(WorkflowRequestRecord.created_at))]


class PrepareTrip(BaseModel):
    model_config = ConfigDict(extra='forbid')
    trip_request: TripRequest


class AnonymousSessionView(BaseModel):
    anonymous_session_id: UUID
    expires_at: datetime


@router.post('/anonymous-sessions', response_model=AnonymousSessionView, status_code=201)
def create_anonymous_session(session: Session = Depends(get_session)):
    now = datetime.now(timezone.utc)
    row = AnonymousSessionRecord(anonymous_session_id=uuid4(), expires_at=now + ANONYMOUS_SESSION_TTL,
        last_seen_at=now)
    session.add(row)
    session.flush()
    return row


class NewConversation(Input):
    trip_details: ChatTripDetails | None = None
    trip_id: UUID | None = None
    title: Label | None = None


class RenameConversation(Input):
    title: Label


class ConversationSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    conversation_id: UUID
    trip_id: UUID | None
    request_id: UUID | None
    title: str | None
    revision: int
    updated_at: datetime


@router.post('/conversations', response_model=ConversationView, status_code=201)
def create_conversation(body: NewConversation | None = None, principal: ChatPrincipal = Depends(get_chat_principal),
                        session: Session = Depends(get_session)):
    data = body or NewConversation()
    row = ConversationRepository(session, principal).create(trip_id=data.trip_id, title=data.title)
    if data.trip_details:
        row.trip_details = data.trip_details.model_dump(exclude_none=True)
        session.flush()
    return row


@router.post('/conversations/{conversation_id}/trip-details', response_model=ConversationView)
def save_trip_details(conversation_id: UUID, body: ChatTripDetails,
                      principal: ChatPrincipal = Depends(get_chat_principal), session: Session = Depends(get_session)):
    repository = ConversationRepository(session, principal)
    row = repository.get(conversation_id, lock=True)
    row.trip_details = row.trip_details | body.model_dump(exclude_none=True)
    session.flush()
    return conversation_view(repository, row)


@router.patch('/conversations/{conversation_id}', response_model=ConversationSummary)
def rename_conversation(conversation_id: UUID, body: RenameConversation,
                        principal: ChatPrincipal = Depends(get_chat_principal), session: Session = Depends(get_session)):
    row = ConversationRepository(session, principal).get(conversation_id, lock=True)
    row.title = body.title
    session.flush()
    return row


@router.delete('/conversations/{conversation_id}', status_code=204)
def delete_conversation(conversation_id: UUID, principal: ChatPrincipal = Depends(get_chat_principal),
                        session: Session = Depends(get_session)):
    row = ConversationRepository(session, principal).get(conversation_id, lock=True, nowait=True)
    # Supplemental search commits release the row lock, but the active turn
    # retains its advisory lock on a separate connection until it finishes.
    if (session.bind is not None and session.bind.dialect.name == 'postgresql'
            and not try_chat_turn_lock(session, conversation_id)):
        raise StaleTurn('A turn is still being processed')
    if row.trip_id is not None and principal.is_authenticated:
        trip = session.scalar(select(TripRecord).where(TripRecord.trip_id == row.trip_id,
            TripRecord.user_id == principal.user_id).with_for_update())
        if trip is not None and trip.preference_ledger:
            ledger = dict(trip.preference_ledger)
            for key in ('active', 'resume'):
                if ledger.get(key, {}).get('conversation_id') == str(conversation_id):
                    ledger.pop(key)
            trip.preference_ledger = ledger
    session.delete(row)
    session.flush()


@router.get('/conversations/{conversation_id}', response_model=ConversationView)
def get_conversation(conversation_id: UUID, principal: ChatPrincipal = Depends(get_chat_principal),
                     session: Session = Depends(get_session)):
    repository = ConversationRepository(session, principal)
    return conversation_view(repository, repository.get(conversation_id))


def conversation_view(repository, conversation):
    view = ConversationView.model_validate(conversation)
    view.turn_context = TurnReferences.model_validate(resume_context(repository, conversation))
    return view


@router.post('/conversations/{conversation_id}/prepare-trip', response_model=ConversationView)
def prepare_trip(conversation_id: UUID, body: PrepareTrip, principal: ChatPrincipal = Depends(get_chat_principal),
                 session: Session = Depends(get_session)):
    return ConversationRepository(session, principal).prepare_trip(conversation_id, body.trip_request)
