"""Scope all memory operations to the conversation authorized by the chat API."""
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import String, cast, or_, select, true, update
from sqlalchemy.orm import aliased

from ai.logging import log_execution
from ai.schemas.chat_memory import (
    COMPACTION_BATCH, COMPACTION_THRESHOLD, MEMORY_CATALOG_RECEIPT_KEY, RECENT_TURNS,
    MemoryMessage, MemorySnapshot, MemoryTurn, ReceiptEvidence, RollingSummary, SummaryUpdate,
)
from ai.schemas.place_contracts import PlaceReceipt
from app.db.models import ConversationRecord, ConversationTurnRecord, MessageRecord
from shared.contracts import PendingQuestion


def _receipt_evidence(conversation_id, assistant_id, receipt):
    if receipt is None or receipt.assistant_id != str(assistant_id):
        return ()
    evidence = []
    try:
        places = PlaceReceipt.model_validate(receipt.places)
    except ValidationError:
        places = None
    if (places and places.conversation_id == str(conversation_id)
            and places.assistant_message_id == str(assistant_id)):
        for choice in places.choices:
            evidence.append(ReceiptEvidence(reference_id=choice.reference_id))
        if receipt.tool_status == 'FOUND':
            recent = places.recent_places or ([places.recent] if places.recent else [])
            for place in recent:
                evidence.append(ReceiptEvidence(reference_id=place.reference_id, status='completed',
                    fact=f'{place.name} (place_id: {place.place_id})'))
        source_ids = {place.reference_id for place in places.recent_places}
        if places.recent:
            source_ids.add(places.recent.reference_id)
        for raw in receipt.catalog if isinstance(receipt.catalog, list) else ():
            try:
                item = ReceiptEvidence.model_validate(raw)
            except ValidationError:
                continue
            if item.reference_id in source_ids and item.fact and item.status == 'completed':
                evidence.append(item)
    for raw in receipt.questions if isinstance(receipt.questions, list) else ():
        try:
            question = PendingQuestion.model_validate(raw)
        except ValidationError:
            continue
        if question.question_id and question.status in {'open', 'answered', 'cancelled', 'superseded'}:
            key = str(question.question_id)
            status = {'open': 'pending', 'answered': 'completed', 'cancelled': 'cancelled',
                      'superseded': 'cancelled'}[question.status]
            evidence.append(ReceiptEvidence(reference_id=key, status=status))
    try:
        artifact = str(UUID(receipt.itinerary_id))
    except (ValueError, TypeError, AttributeError):
        pass
    else:
        evidence.append(ReceiptEvidence(reference_id=artifact, status='completed'))
    return tuple(dict.fromkeys(evidence))


class ConversationMemoryRepository:
    def __init__(self, session, conversation: ConversationRecord):
        self.session = session
        self.conversation = conversation

    def _pairs(self, *, after, before=None, newest, limit, references_only=False):
        user, adjacent, assistant = (aliased(MessageRecord) for _ in range(3))
        # Seek the immediate next row in this conversation. A dangling user
        # message cannot claim another user's reply across a gap.
        next_row = (select(adjacent.message_id)
            .where(adjacent.conversation_id == user.conversation_id, adjacent.memory_seq > user.memory_seq)
            .order_by(adjacent.memory_seq).limit(1).correlate(user).lateral())
        query = (select(user, assistant).select_from(user).join(next_row, true())
            .join(assistant, assistant.message_id == next_row.c.message_id)
            .where(user.conversation_id == self.conversation.conversation_id,
                   user.memory_seq > after, user.role == 'user', assistant.role == 'assistant'))
        if before is not None:
            query = query.where(assistant.memory_seq < before)
        response = ConversationTurnRecord.response_payload
        favorite = select(ConversationTurnRecord.input_id).where(
            ConversationTurnRecord.conversation_id == user.conversation_id,
            ConversationTurnRecord.message_id == user.message_id,
            response['assistant']['message_id'].astext == cast(assistant.message_id, String),
            or_(response['_favorite_turn'].as_boolean().is_(True),
                response['_travel_preferences_turn'].as_boolean().is_(True))).exists()
        query = query.where(~favorite)
        if references_only:
            receipt = ConversationTurnRecord
            payload = receipt.response_payload
            has_reference = select(receipt.input_id).where(
                receipt.conversation_id == user.conversation_id, receipt.message_id == user.message_id,
                payload['assistant']['message_id'].astext == cast(assistant.message_id, String),
                or_(payload['assistant']['itinerary_id'].astext.is_not(None),
                    payload['tool_status'].astext.in_(('FOUND', 'NEEDS_CHOICE')),
                    payload[MEMORY_CATALOG_RECEIPT_KEY].astext.is_not(None),
                    payload['questions'].astext.not_in(('[]', 'null'))),
            ).exists()
            query = query.where(has_reference)
        ordering = user.memory_seq.desc() if newest else user.memory_seq
        rows = self.session.execute(query.order_by(ordering).limit(limit)).all()
        return list(reversed(rows)) if newest else rows

    def load(self, *, before=None):
        conversation = self.conversation
        cursor = conversation.summary_upto_seq
        summary = None
        if conversation.rolling_summary is not None:
            try:
                summary = RollingSummary.model_validate(conversation.rolling_summary)
            except ValidationError:
                log_execution(step='chat.memory.load', event_type='memory.load', phase='failed',
                              error='INVALID_STORED_SUMMARY')
                summary = None
        # If derived data is invalid, keep raw history readable and leave its
        # persisted cursor alone. A new summary may rebuild from sequence zero.
        after = cursor if summary is not None else 0
        newest = self._pairs(after=after, before=before, newest=True, limit=COMPACTION_THRESHOLD)
        recent_rows = newest[-RECENT_TURNS:]
        if len(newest) == COMPACTION_THRESHOLD:
            oldest_rows = self._pairs(after=after, before=before, newest=False, limit=COMPACTION_BATCH)
        else:
            oldest_rows = newest[:min(COMPACTION_BATCH, max(0, len(newest) - 1))]
        important_rows = self._pairs(after=after, before=recent_rows[0][0].memory_seq,
            newest=True, limit=RECENT_TURNS, references_only=True) if len(newest) > RECENT_TURNS else []
        ids = {user.message_id for user, _ in recent_rows + oldest_rows + important_rows}
        receipts = {}
        if ids:
            turn = ConversationTurnRecord
            payload = turn.response_payload
            receipt_query = select(turn.message_id, payload['assistant']['message_id'].astext.label('assistant_id'),
                payload['assistant']['itinerary_id'].astext.label('itinerary_id'),
                payload['tool_status'].astext.label('tool_status'), payload['questions'].label('questions'),
                payload['_place_lookup'].label('places'),
                payload[MEMORY_CATALOG_RECEIPT_KEY].label('catalog')).where(
                    turn.conversation_id == conversation.conversation_id, turn.message_id.in_(ids),
                    payload.is_not(None))
            receipts = {row.message_id: row for row in self.session.execute(receipt_query)}

        def project(rows):
            return tuple(MemoryTurn(
                user=MemoryMessage(sequence=user.memory_seq, role='user', content=user.content),
                assistant=MemoryMessage(sequence=assistant.memory_seq, role='assistant', content=assistant.content,
                    evidence=_receipt_evidence(conversation.conversation_id, assistant.message_id,
                                               receipts.get(user.message_id)))) for user, assistant in rows)

        important = tuple(turn for turn in project(important_rows) if turn.assistant.evidence)
        snapshot = MemorySnapshot(cursor=cursor, summary=summary, recent=project(recent_rows), important=important,
                                  oldest=project(oldest_rows), threshold_reached=len(newest) == COMPACTION_THRESHOLD)
        log_execution(step='chat.memory.load', event_type='memory.load', phase='completed',
            result={'cursor': cursor, 'recent_turns': len(snapshot.recent), 'important_turns': len(important),
                    'batch_candidates': len(snapshot.oldest),
                    'threshold_reached': snapshot.threshold_reached})
        return snapshot

    def save(self, candidate: SummaryUpdate) -> bool:
        row = ConversationRecord
        cursor_exists = select(MessageRecord.message_id).where(
            MessageRecord.conversation_id == self.conversation.conversation_id,
            MessageRecord.memory_seq == candidate.cursor, MessageRecord.role == 'assistant').exists()
        result = self.session.execute(update(row).where(
            row.conversation_id == self.conversation.conversation_id,
            row.summary_upto_seq == candidate.expected_cursor, cursor_exists,
        ).values(rolling_summary=candidate.summary.model_dump(mode='json'),
                 summary_upto_seq=candidate.cursor).execution_options(synchronize_session=False))
        return result.rowcount == 1
