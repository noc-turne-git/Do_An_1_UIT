"""Turn envelopes and lifecycle seeds shared by every transport."""
from dataclasses import dataclass
from uuid import UUID, uuid4

from pydantic import Field
from ai.schemas.chat_memory import ReceiptEvidence, SummaryUpdate
from ai.schemas.place_contracts import PlaceTurnState
from ai.schemas.search_tools import SearchPresentation
from ai.schemas.destination_showcase import DestinationShowcase
from ai.workflows.destination.next_trip import NextTripOffer
from ai.schemas.travel_preferences import ManagementCard
from ai.schemas.favorite_places import FavoriteCard, FavoriteChoice, FavoriteProposal, ListFavorites
from shared.contracts import (TripRequest, Destination, DestinationConversation, DestinationResult,
                              Model, PendingQuestion)
from shared.errors import ApplicationError


class StaleTurn(ApplicationError, ValueError):
    def __init__(self, message):
        super().__init__('stale_turn', message)


class DestinationConsultation(Model):
    """Conversation-local offer, before a planning workflow exists."""
    episode_id: UUID = Field(default_factory=uuid4)
    conversation: DestinationConversation = Field(default_factory=DestinationConversation)
    question: PendingQuestion | None = None
    resolved: DestinationResult | None = None
    next_trip_disposition: str | None = Field(default=None, exclude_if=lambda value: value is None)


@dataclass
class TurnResult:
    request: TripRequest | None
    reply: str | None = None
    error: str | None = None
    planning: bool = True
    run: object | None = None
    tool_status: str | None = None
    handoff_id: str | None = None
    diagnostic_run_id: str | None = None
    consultation: DestinationConsultation | None = None
    place_lookup: PlaceTurnState | None = None
    route_result: object | None = None
    search_results: SearchPresentation | None = None
    destination_showcase: DestinationShowcase | None = None
    memory_update: SummaryUpdate | None = None
    memory_catalog_evidence: tuple[ReceiptEvidence, ...] = ()
    planning_turn: bool = False
    itinerary_card: bool = False  # This turn shows the accepted itinerary: a new one, or read_result.
    favorite_turn: bool = False
    favorite_proposal: FavoriteProposal | None = None
    favorite_card: FavoriteCard | None = None
    favorite_choices: tuple[FavoriteChoice, ...] = ()
    favorite_choices_saved_only: bool = True
    favorite_page: ListFavorites | None = None
    saved_places_changed: bool = False
    travel_preferences_turn: bool = False
    travel_preferences_card: ManagementCard | None = None
    travel_preferences_changed: bool = False
    next_trip_offer: NextTripOffer | None = None
    edit_failure: object | None = None  # The accepted itinerary was kept; explains why.


def check_reference(previous, *, consultation=None, workflow_id=None, episode_id=None, question_id=None,
                    answer=None, expected_transitions=None):
    """Run before any model sees the message, including explicit-input turns."""
    if expected_transitions is not None and (
            previous is None or previous.transitions != expected_transitions):
        raise StaleTurn('Workflow changed; reload before submitting')
    if workflow_id is not None and (previous is None or previous.state.request_id != workflow_id):
        raise StaleTurn('Response belongs to another workflow')
    if answer is not None:
        if question_id is not None and question_id != answer.question_id:
            raise StaleTurn('Conflicting question references')
        if episode_id is not None and episode_id != answer.episode_id:
            raise StaleTurn('Conflicting episode references')
        question_id, episode_id = answer.question_id, answer.episode_id
    if consultation is not None:
        if previous is not None or (episode_id is not None and consultation.episode_id != episode_id):
            raise StaleTurn('Response belongs to another consultation')
        question = consultation.question
        if question_id is not None and (question is None or question.question_id != question_id
                or episode_id != question.episode_id or question.status != 'open'):
            raise StaleTurn('Destination choice has changed')
        if answer is not None:
            try:
                answer.validate_for(question)
            except ValueError as exc:
                raise StaleTurn(str(exc)) from exc
        return question
    if episode_id is not None and (previous is None or not previous.state.destination_episode
            or previous.state.destination_episode.episode_id != episode_id):
        raise StaleTurn('Response belongs to another episode')
    if question_id is None and answer is None:
        return None
    if previous is None or previous.state.status in {'completed', 'failed'}:
        raise StaleTurn('Terminal workflow cannot accept answers')
    question = next((q for q in previous.pending_questions
                     if q.question_id == question_id and q.status == 'open'), None)
    if question is None or episode_id is None or question.episode_id != episode_id:
        raise StaleTurn('Question is closed, superseded, or belongs to another episode')
    try:
        question.require_actionable()
        if answer is not None:
            answer.validate_for(question)
    except ValueError as exc:
        raise StaleTurn(str(exc)) from exc
    return question


def seed_after_failed(previous: TripRequest, destination: Destination, raw_prompt: str):
    """Approved Lifecycle B baseline; never carry destination candidates/metadata."""
    if (destination.selection_intent != 'EXPLICIT' or destination.selection_authority != 'USER'
            or destination.selection_mode != 'explicit' or not destination.city
            or not destination.city.strip()):
        raise StaleTurn('A new explicit user destination is required after failure')
    data = previous.model_dump(mode='json')
    data['destination'] = destination.model_dump(mode='json')
    for key in ('field_sources', 'field_confidences', 'field_decisions'):
        data['meta'][key] = {k: v for k, v in data['meta'].get(key, {}).items()
                             if not k.startswith('destination.')}
    data['meta']['field_sources'].update({'destination.city': 'user', 'destination.selection_mode': 'user'})
    data['meta'].update(raw_prompt=raw_prompt, parser_status=None)
    data['missing_fields'] = []
    return TripRequest.model_validate(data)
