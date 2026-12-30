"""A validated server turn and its bounded, read-only projection for the orchestrator."""
from dataclasses import dataclass, field
import json
from collections.abc import Callable
from datetime import date
from uuid import UUID

from ai.agents.destination.timezone import VIETNAM_TIMEZONE, timezone_or_none
from ai.schemas.chat_memory import MemorySnapshot
from ai.workflows.planning.graph_workflow import GraphRun
from ai.schemas.place_contracts import ALL_INTERESTS, CostContext, DetailFields, PlaceReference, SearchContext
from ai.schemas.destination_showcase import DestinationShowcase
from ai.schemas.favorite_places import FavoriteChoice, ListFavorites
from ai.workflows.request_updates import empty_request
from ai.workflows.turns import DestinationConsultation, StaleTurn, check_reference
from shared.contracts import (AnswerHistory, CONSTRAINT_SCOPES, PendingQuestion, SCHEDULING_PACES,
                              SUPPORTED_SCHEDULING_PACES, TripRequest)
from ai.schemas.request_schema import request_guide
from ai.workflows.planning.answers import model_question


def _field_guide():
    return request_guide()[0].copy()


def _previous_request(base):
    # Explicit zero, empty collections, refusals and default provenance matter.
    data = base.model_dump(mode='json', exclude_none=True, exclude={
        'schema_version': True, 'missing_fields': True,
        'destination': {'selection_provenance'},
        'meta': {'raw_prompt', 'field_confidences', 'parser_status'},
    })
    data['destination'].setdefault('city', None)
    if base.daily_preferences:
        # Replacing a list requires complete objects, including required nullable keys.
        data['daily_preferences'] = [day.model_dump(mode='json') for day in base.daily_preferences]
    decisions = data['meta']['field_decisions']
    data['meta']['field_decisions'] = {k: v for k, v in decisions.items() if v != 'UNASKED'}
    known = data['meta']['field_decisions'].keys() | data['meta']['field_sources'].keys()
    # Remove only unfilled containers. Zero counts and explicit empty lists
    # describe user decisions, and destination resets must remain visible.
    for group in ('trip', 'travelers', 'budget', 'preferences'):
        data[group] = {k: v for k, v in data[group].items()
                       if v not in ([], {}) or f'{group}.{k}' in known}
    return {k: v for k, v in data.items() if v not in ([], {}) or k in known}


@dataclass
class TurnContext:
    content: str
    history: list
    correlation_id: str
    conversation_id: str | None
    current_date: date
    previous: GraphRun | None = None
    consultation: DestinationConsultation | None = None
    seed: TripRequest | None = None
    trip_id: UUID | None = None
    request_id: UUID | None = None
    workflow_id: UUID | None = None
    episode_id: UUID | None = None
    question_id: UUID | None = None
    destination_option_id: str | None = None
    answer: AnswerHistory | None = None
    expected_transitions: int | None = None
    trip_details: dict = field(default_factory=dict)
    place_refs: tuple[PlaceReference, ...] = ()
    place_choice_fields: DetailFields | None = None
    cost_context: CostContext | None = None
    search_context: SearchContext | None = None
    destination_showcase: DestinationShowcase | None = None
    memory: MemorySnapshot | None = None
    favorite_places: tuple[FavoriteChoice, ...] = ()
    favorite_page: ListFavorites | None = None
    # Reads the latest itinerary this chat completed, for turns whose own run has none.
    earlier_itinerary: Callable | None = None
    question: PendingQuestion | None = field(init=False)
    request: TripRequest = field(init=False)

    def __post_init__(self):
        self.question = check_reference(self.previous, consultation=self.consultation, workflow_id=self.workflow_id,
            episode_id=self.episode_id, question_id=self.question_id, answer=self.answer,
            expected_transitions=self.expected_transitions)
        if self.answer and self.answer.answer_raw != self.content:
            raise StaleTurn('Answer text differs from its reference')
        if self.destination_option_id is not None:
            if (self.answer or not self.question or self.question.kind != 'destination_choice'
                    or self.question_id != self.question.question_id or self.episode_id != self.question.episode_id
                    or not any(o.option_id == self.destination_option_id for o in self.question.options)):
                raise StaleTurn('Select an option from the open destination question')
        previous = self.previous
        if previous and self.question is None:
            self.question = next((q for q in previous.pending_questions if q.status == 'open'), None)
        source = previous.outputs.get('request_parser') if previous else None
        self.request = (source or self.seed or empty_request()).model_copy(deep=True)
        if self.cost_context and self.cost_context.trip_facts != self.trip_cost_facts:
            # The trip was edited after the estimate. Keep its places, not its older counts.
            self.cost_context = CostContext(trip_facts=self.trip_cost_facts, meal_area=self.cost_context.meal_area,
                web_prices=self.cost_context.web_prices,
                places=[fact.model_copy(update={'nights': None}) for fact in self.cost_context.places])

    @property
    def trip_cost_facts(self) -> str:
        """Identify the trip facts that a cost estimate can inherit."""
        trip = self.request.trip
        return json.dumps([self.request.travelers.model_dump(mode='json'), trip.model_dump(mode='json', include={
            'start_date', 'end_date', 'duration_days', 'lodging_required', 'lodging_nights', 'room_requirement'})],
            sort_keys=True)

    @property
    def saved_pace_requires_profile(self) -> bool:
        pace = self.request.preferences.pace
        return (pace is not None and pace not in SUPPORTED_SCHEDULING_PACES
                and self.request.meta.field_sources.get('preferences.pace') == 'user')

    def update_base(self):
        request = self.request.model_copy(deep=True)
        if self.previous and self.previous.state.status == 'failed':
            request.destination = empty_request().destination
            for key in ('field_sources', 'field_confidences', 'field_decisions'):
                fields = getattr(request.meta, key)
                setattr(request.meta, key, {k: v for k, v in fields.items() if not k.startswith('destination.')})
            request = TripRequest.model_validate(request.model_dump())
        return request

    def _recent_messages(self):
        return self.history[-12:] if self.memory is None else [
            {'role': message.role, 'content': message.content}
            for turn in self.memory.recent for message in turn.messages
        ]

    def destination_messages(self):
        """Read-only trip context for ranking and advice, including free-form preferences."""
        recent = [m['content'] for m in self._recent_messages()
                  if m.get('role') == 'user' and isinstance(m.get('content'), str)]
        return recent[-3:] + [self.content]

    def model_input(self):
        base = self.update_base()
        run = self.previous
        question = self.question
        active = None
        history = self._recent_messages()
        if question:
            active = question.model_dump(mode='json', include={
                'kind', 'fields', 'items', 'options', 'constraint_proposal'})
            active['options'].sort(key=lambda option: option.get('rank') or 0)
            if not question.items:
                active['items'] = [dict(no=1, fields=question.fields, text=question.question)]
            if question.kind == 'planning_interaction':
                active['interaction'] = model_question(question)
            # The numbered text already appears in items. Keep user messages and
            # the rest of each assistant reply, including destination confirmations.
            if self.memory is None:
                history = [dict(msg, content=msg['content'].removesuffix(question.question).rstrip())
                           if msg.get('role') == 'assistant' and isinstance(msg.get('content'), str)
                           else msg for msg in history]
                history = [msg for msg in history if msg.get('content') != '']
                if question.kind == 'trip_request':
                    history = history[-4:]
            if not active['options']:
                active.pop('options')
            if active['constraint_proposal'] is None:
                active.pop('constraint_proposal')
        zone = timezone_or_none(base.trip.timezone) or timezone_or_none(VIETNAM_TIMEZONE)
        projection = dict(content=self.content, history=history, trip_details=self.trip_details,
            current_date=self.current_date.isoformat(), timezone=zone.key,
            previous_request=_previous_request(base),
            active_question=active, itinerary_requested=run.itinerary_requested if run else False,
            destination_phase=(run.destination_conversation.phase if run else
                               self.consultation.conversation.phase if self.consultation else None),
            workflow_status=run.state.status if run else None,
            trip_request_schema=_field_guide(), value_types=request_guide()[1].copy(),
            constraint_scopes=CONSTRAINT_SCOPES.copy())
        if self.saved_pace_requires_profile:
            projection['saved_pace_requires_profile'] = {
                'field': 'preferences.pace',
                'saved_value': base.preferences.pace,
                'allowed_values': SCHEDULING_PACES,
            }
        if self.place_refs:
            projection['place_refs'] = [
                ref.model_dump(mode='json', exclude_none=True, exclude={'external_id'})
                for ref in self.place_refs
            ]
        if self.place_choice_fields:
            projection['place_choice_fields'] = self.place_choice_fields
        if self.cost_context:
            projection['cost_context'] = self.cost_context.model_dump(
                mode='json', exclude_defaults=True, exclude={'trip_facts': True, 'places': {
                    '__all__': {'reference': {'address', 'external_id', 'source'}}},
                    'web_prices': {'__all__': {'query', 'sources'}}})
        if self.search_context:
            # The numbered results are already in place_refs.
            projection['search_context'] = dict(
                criteria=self.search_context.criteria.model_dump(mode='json', exclude_none=True),
                near=self.search_context.anchor.reference.name if self.search_context.anchor else None,
                shown=len(self.search_context.shown_ids), has_more=self.search_context.has_more)
            if self.search_context.interest_options:
                # The numbers match the ones in the question.
                projection['search_context']['interest_options'] = [
                    dict(number=1, id=ALL_INTERESTS), *(dict(number=number, id=option.id, label=option.label)
                    for number, option in enumerate(self.search_context.interest_options, 2))]
            if self.search_context.pending:
                projection['search_context']['open_question'] = self.search_context.pending
        if self.destination_showcase is not None:
            projection['destination_showcase'] = self.destination_showcase.reference_context()
        if self.memory is not None and run:
            projection['artifacts'] = run.state.artifacts.model_dump(mode='json', exclude_none=True)
        return {k: v for k, v in projection.items() if v is not None and v != {}}
