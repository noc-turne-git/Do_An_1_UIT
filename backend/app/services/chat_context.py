"""Build the server side of a chat turn after ownership and receipt checks."""
from sqlalchemy import select

from ai.interface import GraphRun, StaleTurn, empty_request
from ai.logging import log_execution
from ai.orchestration.turns import check_reference
from app.db.models import MessageRecord
from app.services.conversations import ConversationWorkflowPersistence
from shared.contracts import TripRequest


def load_chat_context(session, principal, conversation, receipt, body):
    persistence = (ConversationWorkflowPersistence(session, principal.user_id, conversation, receipt)
                   if principal.is_authenticated else None)
    previous_run = None
    if persistence is not None and conversation.request_id:
        row = persistence.request(conversation.request_id, lock=True)
        if row.graph_snapshot is None and row.status != 'parsing':
            raise StaleTurn('Legacy conversation has no resumable graph; history remains available')
        if row.graph_snapshot is not None:
            previous_run = persistence.load_graph(conversation.request_id)
    elif not principal.is_authenticated and conversation.guest_graph_snapshot:
        previous_run = GraphRun.model_validate(conversation.guest_graph_snapshot)
    check_reference(previous_run, workflow_id=body.workflow_id, episode_id=body.episode_id,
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
    if snapshot:
        state = snapshot['state']
        context['workflow_id'] = state['request_id']
        context['expected_transitions'] = snapshot.get('transitions', 0)
        episode = state.get('destination_episode')
        if episode:
            context['episode_id'] = episode['episode_id']
            active = next((q for q in snapshot.get('pending_questions', [])
                           if q.get('status') == 'open' and q.get('episode_id') == episode['episode_id']), None)
            if active:
                context['question_id'] = active['question_id']
    return context
