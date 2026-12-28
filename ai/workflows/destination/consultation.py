"""Verify chat recommendations and choices before a planning workflow is needed."""
from uuid import uuid4

from ai.agents.destination.agent import AreaRanking
from ai.logging import trace_span
from ai.workflows.clarification.clarification_questions import attach_identity, prepare_question, specifications
from ai.agents.destination.resolution import (
    apply_destination_action, apply_resolved_destination, validate_destination_output,
)
from ai.agents.destination.timezone import apply_destination_timezone
from ai.workflows.turns import DestinationConsultation, TurnResult
from shared.errors import ApplicationError


async def consult(context, request, action, catalog, available, *, ranking: AreaRanking | None = None):
    state = (context.consultation.model_copy(deep=True) if context.consultation
             else DestinationConsultation())
    conversation = state.conversation
    conversation.last_feedback = context.content
    provenance = dict(source='user', evidence=context.content, episode_id=state.episode_id)
    if state.question:
        provenance['question_id'] = state.question.question_id
    if state.resolved and ranking is not None and action != 'suggest_again':
        raise ValueError('Use suggest_again to request alternatives to a confirmed destination')
    request = apply_destination_action(request, conversation, action, provenance,
        new_explicit=request.destination.selection_intent == 'EXPLICIT' and not state.resolved,
        resolved=state.resolved)
    if ranking is not None and request.destination.selection_intent == 'EXPLICIT':
        raise ValueError('A chosen city cannot be replaced by a recommendation')
    with trace_span('destination_consultation'):
        evidence = conversation.model_dump(mode='json')
        evidence['traveler_messages'] = context.destination_messages()
        result = await catalog.select(request, context=evidence,
                                      available=available, ranking=ranking)
        result = validate_destination_output(request, result, conversation)
    if result.selection_status == 'needs_user_choice':
        conversation.candidates = result.candidate_regions
        conversation.candidate_batches.append(result.candidate_regions)
        conversation.phase = 'awaiting_choice'
        conversation.decision_source = None
        state.resolved = None
        state.question = attach_identity(prepare_question(specifications(result)[0]),
            question_id=uuid4(), episode_id=state.episode_id,
            intent_snapshot=request.destination.selection_intent, round=len(conversation.candidate_batches))
    elif result.selection_status == 'selected':
        request = apply_resolved_destination(request, result)
        request = apply_destination_timezone(request, result.selected_region)
        state.resolved = result
        state.question = None
        conversation.phase = 'resolved'
        conversation.decision_source = result.destination_source
    else:
        raise ApplicationError('no_valid_candidate', result.selection_reason)
    conversation.delegated_candidate_ids = []
    return TurnResult(request, planning=False, consultation=state)
