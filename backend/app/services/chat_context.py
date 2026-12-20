"""Build the server side of a chat turn after ownership and receipt checks."""
from sqlalchemy import select

from ai.interface import GraphRun, empty_request
from ai.logging import log_execution
from ai.orchestration.turns import DestinationConsultation, check_reference
from app.db.models import MessageRecord
from app.services.conversations import ConversationWorkflowPersistence
from shared.contracts import TripRequest


def load_consultation(conversation):
    # This JSON column holds conversation-local state before a workflow exists.
    # Legacy guest graph snapshots have a 'state' key instead.
    snapshot = conversation.guest_graph_snapshot
    if not conversation.request_id and snapshot and 'destination_consultation' in snapshot:
        return DestinationConsultation.model_validate(snapshot['destination_consultation'])
    return None


def load_chat_context(session, principal, conversation, receipt, body):
    persistence = (ConversationWorkflowPersistence(session, principal.user_id, conversation, receipt)
                   if principal.is_authenticated else None)
    previous_run = None
    if persistence is not None and conversation.request_id:
        previous_run = persistence.load_for_chat()
    elif not principal.is_authenticated and conversation.guest_graph_snapshot and not load_consultation(conversation):
        previous_run = GraphRun.model_validate(conversation.guest_graph_snapshot)
    check_reference(previous_run, consultation=load_consultation(conversation),
        workflow_id=body.workflow_id, episode_id=body.episode_id,
        question_id=body.question_id, answer=body.answer, expected_transitions=body.expected_transitions)
    rows = list(session.scalars(select(MessageRecord).where(
        MessageRecord.conversation_id == conversation.conversation_id)
        .order_by(MessageRecord.created_at.desc(), MessageRecord.message_id.desc()).limit(12)))
    history = [dict(role=row.role, content=row.content) for row in reversed(rows)]
    log_execution(event_type='database.read', phase='completed', step='chat.history',
                  input={'operation': 'recent_messages', 'conversation_id': conversation.conversation_id,
                         'limit': 12}, result={'operation': 'recent_messages', 'count': len(rows),
                          'messages': history, 'message_ids': [row.message_id for row in rows]})
    previous = (previous_run.outputs.get('request_parser') if previous_run else None)
    if previous is None:
        previous = (TripRequest.model_validate(conversation.trip_request)
                    if conversation.trip_request else empty_request())
    return persistence, previous_run, previous, history


def resume_context(repository, conversation):
    """Expose references only. Validate them again under the writer lock on POST."""
    snapshot = (repository.request(conversation.request_id).graph_snapshot
                if conversation.request_id and repository.principal.is_authenticated
                else conversation.guest_graph_snapshot)
    context = {'expected_revision': conversation.revision or 0}
    consultation = load_consultation(conversation)
    if consultation:
        context['episode_id'] = consultation.episode_id
        if consultation.question:
            context['question_id'] = consultation.question.question_id
        return context
    if snapshot:
        state = snapshot['state']
        context['workflow_id'] = state['request_id']
        context['expected_transitions'] = snapshot.get('transitions', 0)
        if snapshot.get('interaction') is not None:
            context['expected_input_revision'] = snapshot['interaction']['input_revision']
        episode = state.get('destination_episode')
        if episode:
            context['episode_id'] = episode['episode_id']
            active = next((q for q in snapshot.get('pending_questions', [])
                           if q.get('status') == 'open' and q.get('episode_id') == episode['episode_id']), None)
            if active:
                context['question_id'] = active['question_id']
    return context
