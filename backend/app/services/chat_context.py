"""Build the server side of a chat turn after ownership and receipt checks."""
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from ai.interface import GraphRun, empty_request
from ai.logging import log_execution
from ai.schemas.chat_memory import MEMORY_CATALOG_RECEIPT_KEY
from ai.schemas.place_contracts import PlaceReceipt, PlaceReference, SearchContext
from ai.schemas.destination_showcase import DestinationShowcase
from ai.workflows.turns import DestinationConsultation, check_reference
from app.db.models import ConversationTurnRecord, MessageRecord
from app.repositories.conversation_memory import ConversationMemoryRepository
from app.services.conversations import ConversationWorkflowPersistence
from shared.contracts import TripRequest
from shared.errors import ApplicationError
from shared.planning_endpoints import VIRTUAL_IDS


PLACE_RECEIPT_KEY = '_place_lookup'
ITINERARY_REFERENCE_LIMIT = 36


def load_place_receipt(session, conversation, history_rows):
    user = next((row for row in history_rows if row.role == 'user'), None)
    assistant = next((row for row in history_rows if row.role == 'assistant'), None)
    if user is None or assistant is None:
        return None
    turn = ConversationTurnRecord
    payload = session.scalar(select(turn.response_payload[PLACE_RECEIPT_KEY]).where(
        turn.conversation_id == conversation.conversation_id, turn.message_id == user.message_id,
        turn.response_payload.is_not(None)).limit(1))
    try:
        receipt = PlaceReceipt.model_validate(payload)
    except ValidationError:
        return None
    if (receipt.conversation_id == str(conversation.conversation_id)
            and receipt.revision == conversation.revision
            and receipt.assistant_message_id == str(assistant.message_id)):
        return receipt
    return None


def load_search_context(session, conversation):
    """Find the latest search even when turns of other tools came after it.

    Favorite and preference turns are hidden from the chat history, so the latest
    receipt alone would lose the search.
    """
    turn = ConversationTurnRecord
    place = turn.response_payload[PLACE_RECEIPT_KEY]
    payload = session.scalar(select(place['search']).join(
        MessageRecord, MessageRecord.message_id == turn.message_id).where(
        turn.conversation_id == conversation.conversation_id, place.has_key('search'))
        .order_by(MessageRecord.created_at.desc(), MessageRecord.message_id.desc()).limit(1))
    try:
        return SearchContext.model_validate(payload) if payload else None
    except ValidationError:
        return None


def load_destination_showcase(session, conversation):
    turn = ConversationTurnRecord
    data = turn.response_payload['assistant']['destination_showcase']
    payload = session.scalar(select(data).join(MessageRecord, MessageRecord.message_id == turn.message_id).where(
        turn.conversation_id == conversation.conversation_id, data.astext.is_not(None))
        .order_by(MessageRecord.created_at.desc(), MessageRecord.message_id.desc()).limit(1))
    try:
        return DestinationShowcase.model_validate(payload) if payload else None
    except ValidationError:
        return None


def showcase_references(showcase):
    if showcase is None:
        return ()
    return tuple(PlaceReference(place_id=p.place_id, name=p.name, area_id=p.area_id, address=p.address,
        source='catalog', reference_id=f'destination:{showcase.question_id}:{p.place_id}') for p in showcase.places)


def itinerary_place_references(run):
    if run is None or run.state.status != 'completed':
        return ()
    itinerary = run.final_result
    validation = run.outputs.get('validator')
    artifacts = run.state.artifacts
    if not (artifacts.itinerary_id and artifacts.validation_result_id and itinerary
            and itinerary == run.outputs.get('planning_engine') and validation and validation.is_valid
            and validation.suggested_action == 'accept' and itinerary.status == 'feasible'
            and itinerary.trip_id == validation.trip_id == run.state.trip_id):
        return ()
    slots = []
    for day in itinerary.days:
        if day.start_location_id:
            slots.append((day, None, 'start', day.start_location_id, None))
        slots.extend((day, index, None, item.place_id, item.kind) for index, item in enumerate(day.activities, 1))
        if day.end_location_id:
            slots.append((day, None, 'end', day.end_location_id, None))
        if len(slots) >= ITINERARY_REFERENCE_LIMIT:
            break
    slots = slots[:ITINERARY_REFERENCE_LIMIT]
    candidates = {item.place_id: dict(name=item.name, address=item.location.address,
                                     external_id=item.google_place_id)
                  for item in run.outputs.get('place_agent', [])}
    refs = []
    for day, position, endpoint, place_id, activity_kind in slots:
        identity = candidates.get(place_id, {
            'name': 'Mốc đầu ngày' if place_id in VIRTUAL_IDS and endpoint == 'start'
            else 'Mốc cuối ngày' if place_id in VIRTUAL_IDS else place_id,
        })
        # Legacy checkpoints can carry IDs outside today's tool input limits.
        try:
            refs.append(PlaceReference(place_id=place_id, source='itinerary', day=day.day, itinerary_date=day.date,
                position=position, endpoint=endpoint, activity_kind=activity_kind, **identity,
                reference_id=f'itinerary:{artifacts.itinerary_id}:{day.day}:{endpoint or position}'))
        except ValidationError:
            continue
    return tuple(refs)


async def fill_itinerary_identities(reader, references):
    """Batch only old itinerary slots whose snapshot has no catalog label."""
    unresolved = {ref.place_id for ref in references if ref.name == ref.place_id and ref.place_id not in VIRTUAL_IDS}
    if not unresolved:
        return references
    try:
        rows = await reader.read_identities(sorted(unresolved))
    except (ApplicationError, TimeoutError) as exc:
        log_execution(step='chat.place_references', event_type='catalog.identity', phase='failed',
                      error=getattr(exc, 'code', 'TOOL_TIMEOUT'))
        return references
    identities = {row['place_id']: dict(row) for row in rows}
    return tuple(
        ref.model_copy(update=identities[ref.place_id])
        if ref.place_id in unresolved and ref.place_id in identities else ref
        for ref in references
    )


def store_place_receipt(payload, conversation, assistant_id, lookup, previous, *, memory_catalog_evidence=()):
    recent = (lookup.recent if lookup else None) or (previous.recent if previous else None)
    recent_places = (lookup.recent_places if lookup and lookup.recent else
                     previous.recent_places if previous else [])
    choices = lookup.choices if lookup else []
    # Keep the last estimate for later follow-ups. Its question is only open on the next turn.
    cost = (lookup.cost if lookup else None) or (
        previous.cost.model_copy(update={'pending': None}) if previous and previous.cost else None)
    search = lookup.search if lookup else None
    if recent is not None or choices or cost or search:
        metadata = PlaceReceipt(conversation_id=str(conversation.conversation_id), revision=conversation.revision,
                                assistant_message_id=str(assistant_id), recent=recent, recent_places=recent_places,
                                choices=choices, fields=lookup.fields if choices else None, cost=cost,
                                search=search)
        payload[PLACE_RECEIPT_KEY] = metadata.model_dump(mode='json')
    if memory_catalog_evidence:
        payload[MEMORY_CATALOG_RECEIPT_KEY] = [item.model_dump(mode='json') for item in memory_catalog_evidence]
    return payload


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


def load_chat_memory(session, conversation, *, before):
    return ConversationMemoryRepository(session, conversation).load(before=before)


def stage_chat_memory(session, conversation, candidate):
    # A supplemental workflow checkpoint can commit the staged user message.
    # Stage derived memory only after the assistant and receipt are ready, so
    # those intermediate commits and resume behavior remain independent.
    try:
        with session.begin_nested():
            saved = ConversationMemoryRepository(session, conversation).save(candidate)
    except SQLAlchemyError as exc:
        log_execution(step='chat.memory.save', event_type='memory.persistence', phase='failed',
                      error=type(exc).__name__)
        return
    log_execution(step='chat.memory.save', event_type='memory.persistence', phase='staged' if saved else 'skipped',
        result={'previous_cursor': candidate.expected_cursor, 'candidate_cursor': candidate.cursor,
                'summary_bytes': len(candidate.summary.model_dump_json().encode('utf-8'))},
        error=None if saved else 'MEMORY_CURSOR_CONFLICT')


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
