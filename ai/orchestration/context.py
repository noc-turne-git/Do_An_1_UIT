"""A validated server turn and its bounded, read-only projection for the orchestrator."""
from dataclasses import dataclass, field
from datetime import date
from uuid import UUID

from ai.orchestration.destination_timezone import VIETNAM_TIMEZONE, timezone_or_none
from ai.orchestration.graph_workflow import GraphRun
from ai.orchestration.request_updates import empty_request
from ai.orchestration.turns import StaleTurn, check_reference
from shared.contracts import AnswerHistory, PendingQuestion, TripRequest


@dataclass
class TurnContext:
    content: str
    history: list
    correlation_id: str
    conversation_id: str | None
    current_date: date
    previous: GraphRun | None = None
    seed: TripRequest | None = None
    trip_id: UUID | None = None
    request_id: UUID | None = None
    workflow_id: UUID | None = None
    episode_id: UUID | None = None
    question_id: UUID | None = None
    answer: AnswerHistory | None = None
    expected_transitions: int | None = None
    trip_details: dict = field(default_factory=dict)
    question: PendingQuestion | None = field(init=False)
    request: TripRequest = field(init=False)

    def __post_init__(self):
        self.question = check_reference(self.previous, workflow_id=self.workflow_id,
            episode_id=self.episode_id, question_id=self.question_id, answer=self.answer,
            expected_transitions=self.expected_transitions)
        if self.answer and self.answer.answer_raw != self.content:
            raise StaleTurn('Answer text differs from its reference')
        previous = self.previous
        if previous and self.question is None:
            self.question = next((q for q in previous.pending_questions if q.status == 'open'), None)
        source = previous.outputs.get('request_parser') if previous else None
        self.request = (source or self.seed or empty_request()).model_copy(deep=True)

    def update_base(self):
        request = self.request.model_copy(deep=True)
        if self.previous and self.previous.state.status == 'failed':
            request.destination = empty_request().destination
            for key in ('field_sources', 'field_confidences', 'field_decisions'):
                fields = getattr(request.meta, key)
                setattr(request.meta, key, {k: v for k, v in fields.items() if not k.startswith('destination.')})
            request = TripRequest.model_validate(request.model_dump())
        return request

    def model_input(self):
        base = self.update_base()
        run = self.previous
        question = self.question
        active = None
        if question:
            active = question.model_dump(mode='json', include={
                'kind', 'fields', 'question', 'items', 'options', 'constraint_proposal'})
            active['options'].sort(key=lambda option: option.get('rank') or 0)
            if not question.items:
                active['items'] = [dict(no=1, fields=question.fields, text=question.question)]
        zone = timezone_or_none(base.trip.timezone) or timezone_or_none(VIETNAM_TIMEZONE)
        return dict(content=self.content, history=self.history[-12:], trip_details=self.trip_details,
            current_date=self.current_date.isoformat(), timezone=zone.key,
            previous_request=base.model_dump(mode='json', exclude={'meta': {'raw_prompt'}}),
            active_question=active, itinerary_requested=run.itinerary_requested if run else False,
            destination_phase=run.destination_conversation.phase if run else None,
            workflow_status=run.state.status if run else None,
            trip_request_schema=TripRequest.model_json_schema())
