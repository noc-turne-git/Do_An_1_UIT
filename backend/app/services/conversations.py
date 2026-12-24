"""Chat ownership and the explicit boundary from a draft to a workflow request."""
from datetime import datetime, timezone
from uuid import uuid4
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError
from shared.errors import ApplicationError
from app.api.auth import ChatPrincipal
from app.db.models import AnonymousSessionRecord, ConversationRecord, ConversationTurnRecord
from ai.workflows.planning.budget_interactions import CHILD_AGES_FIELD
from shared.contracts import TripRequest
from app.repositories.workflows import OwnedRepository, TripRepository, RequestRepository
from app.repositories.artifacts import ArtifactRepository


def require_ready(value: TripRequest) -> TripRequest:
    # Revalidate even Python callers; never trust model_construct or stale flags.
    request = TripRequest.model_validate(value.model_dump(mode='json'))
    required = [request.trip.start_date, request.trip.end_date,
                request.travelers.adults, request.travelers.children]
    if request.missing_fields or any(v is None for v in required):
        raise ApplicationError('incomplete_trip_request', 'TripRequest is missing required information')
    if request.travelers.adults + request.travelers.children < 1:
        raise ApplicationError('incomplete_trip_request', 'At least one traveler is required')
    return request


class ConversationRepository(OwnedRepository):
    def __init__(self, session, principal: ChatPrincipal):
        self.principal = principal
        # Workflow repositories are used only for authenticated conversations.
        super().__init__(session, principal.user_id or uuid4())

    def _owner_clause(self):
        if self.principal.user_id is not None:
            return ConversationRecord.user_id == self.principal.user_id
        session_id = self.principal.anonymous_session_id
        if session_id is None:
            raise ApplicationError('not_found', 'Conversation not found')
        guest = self.session.get(AnonymousSessionRecord, session_id)
        if guest is None or guest.expires_at <= datetime.now(timezone.utc):
            raise ApplicationError('not_found', 'Anonymous session not found or expired')
        guest.last_seen_at = datetime.now(timezone.utc)
        return ConversationRecord.anonymous_session_id == session_id

    def get(self, conversation_id, *, lock=False, nowait=False, share=False):
        query = select(ConversationRecord).where(ConversationRecord.conversation_id == conversation_id,
                                                 self._owner_clause())
        if lock or share:
            query = query.with_for_update(nowait=nowait, read=share)
        try:
            # Flushing the guest heartbeat first would block before FOR UPDATE NOWAIT.
            row = self.session.scalar(query.execution_options(populate_existing=True, autoflush=not nowait))
        except DBAPIError as exc:
            if nowait and getattr(exc.orig, 'sqlstate', None) == '55P03':
                from ai.interface import StaleTurn
                raise StaleTurn('Conversation is busy. Reload after the current turn finishes') from exc
            raise
        if row is None:
            raise ApplicationError('not_found', 'Conversation not found')
        return row

    def list(self, trip_id, limit, offset):
        query = select(ConversationRecord).where(self._owner_clause())
        if trip_id is not None:
            if not self.principal.is_authenticated:
                raise ApplicationError('not_found', 'Trip not found')
            self.trip(trip_id)
            query = query.where(ConversationRecord.trip_id == trip_id)
        return self.session.scalars(query.order_by(ConversationRecord.updated_at.desc(),
            ConversationRecord.conversation_id).offset(offset).limit(limit)).all()

    def child_ages_asked(self, conversation):
        question = {'kind': 'planning_interaction', 'fields': [CHILD_AGES_FIELD]}
        turns = select(ConversationTurnRecord.input_id).where(
            ConversationTurnRecord.conversation_id == conversation.conversation_id,
            ConversationTurnRecord.response_payload.contains({'questions': [question]}),
        )
        return bool(self.session.scalar(select(turns.exists())))

    def create(self, *, trip_id=None, title=None):
        # Validate a guest capability before it can own a new conversation.
        if not self.principal.is_authenticated:
            self._owner_clause()
            if trip_id is not None:
                raise ApplicationError('not_found', 'Trip not found')
        if trip_id is not None:
            self.trip(trip_id)
        row = ConversationRecord(conversation_id=uuid4(), user_id=self.principal.user_id,
            anonymous_session_id=self.principal.anonymous_session_id, revision=0,
            title=title, trip_id=trip_id)
        self.session.add(row)
        self.session.flush()
        return row

    def prepare_trip(self, conversation_id, value: TripRequest):
        if not self.principal.is_authenticated:
            raise ApplicationError('authentication_required', 'Please sign in to save a trip')
        conversation = self.get(conversation_id, lock=True)
        request = require_ready(value)
        payload = request.model_dump(mode='json')
        if conversation.request_id is not None:
            if conversation.trip_request != payload:
                raise ApplicationError('conversation_already_linked', 'Conversation already has a different trip')
            return conversation
        trip = (self.trip(conversation.trip_id) if conversation.trip_id else
                TripRepository(self.session, self.user_id).create(title=request.destination.city,
                    destination=request.destination.city, start_date=request.trip.start_date,
                    end_date=request.trip.end_date, budget=request.budget.amount, currency=request.budget.currency))
        workflow = RequestRepository(self.session, self.user_id).create(trip.trip_id,
                                                                      schema_version=request.schema_version)
        ArtifactRepository(self.session, self.user_id).add(workflow.request_id, 'trip_request', request)
        conversation.trip_id = trip.trip_id
        conversation.request_id = workflow.request_id
        conversation.guest_graph_snapshot = None
        conversation.trip_request = payload
        self.session.flush()
        return conversation


from app.services.persistence import WorkflowPersistence


class ConversationWorkflowPersistence(WorkflowPersistence):
    """Associate the conversation at every durable graph checkpoint."""
    creates_chat_drafts = True

    def __init__(self, session, user_id, conversation, receipt):
        super().__init__(session, user_id)
        self.conversation = conversation
        self.receipt = receipt

    def load_for_chat(self):
        """Authorize and lock once, then validate the snapshot from that row."""
        from ai.interface import StaleTurn
        row = self.request(self.conversation.request_id, lock=True)
        if row.graph_snapshot is not None:
            return self._load_graph(row)
        if row.status != 'parsing':
            raise StaleTurn('Legacy conversation has no resumable graph; history remains available')
        return None

    def _stage_links(self, run):
        conversation = self.conversation
        conversation.trip_id = run.state.trip_id
        conversation.request_id = run.state.request_id
        conversation.guest_graph_snapshot = None
        conversation.active_episode_id = (run.state.destination_episode.episode_id
                                           if run.state.destination_episode else None)
        if 'request_parser' in run.outputs:
            conversation.trip_request = run.outputs['request_parser'].model_dump(mode='json')
        self.receipt.request_id = run.state.request_id

    def _lock_conversation(self):
        self.session.scalar(select(ConversationRecord).where(
            ConversationRecord.conversation_id == self.conversation.conversation_id,
        ).with_for_update().execution_options(populate_existing=True))

    def finish_supplemental_search(self, run, result, activate):
        # Chat acquires the conversation before the workflow. The checkpoint
        # write in activate() can update the conversation in this transaction.
        self._lock_conversation()
        result_run = super().finish_supplemental_search(run, result, activate)
        self._lock_conversation()
        self.session.refresh(self.receipt)
        if self.receipt.response_payload is not None:
            return self.load_graph(run.state.request_id)
        return result_run
