"""Receipt-bound travel-preference interactions. A tool prepares; a chat turn commits."""
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from pydantic import TypeAdapter
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from ai.schemas.travel_preferences import ManagementCard, ManagementResult, ListPreferences
from ai.workflows.turns import StaleTurn
from app.db.models import ConversationTurnRecord, MessageRecord
from app.repositories.profile_preferences import ProfilePreferences
from app.services.travel_preferences import (PreferenceConflict, LegacyReviewRequired, digest, execute_mutation,
                                             inventory, inventory_revision, item_key, values_at, resolve_overlay,
                                             change_legacy_note)
from shared.travel_preferences import PATHS, Mutation

PRIVATE_TURN = '_travel_preferences_turn'
CARD = '_travel_preferences_card'
RESOLUTION = '_travel_preferences_resolution'


class ChatTravelPreferences:
    def __init__(self, session, user_id, conversation, *, enabled):
        self.session = session
        self.repo = ProfilePreferences(session, user_id)
        self.conversation = conversation
        self.enabled = enabled and user_id is not None and conversation.user_id == user_id

    def row(self, *, lock=False):
        row = self.repo.get(lock=lock) if self.enabled else None
        if row is None or not isinstance(row.preferences, dict) or row.preferences.get('longTermMemory', True) is not True:
            return None
        return row

    def make_card(self, raw, *, group=None, cursor=None, limit=10, **kwargs):
        view = inventory(raw, group=group)
        version = view['revision']
        offset = 0
        if cursor:
            prefix, _, signature = cursor.partition('.')
            if not prefix.isdecimal() or signature != digest([str(self.repo.user_id), group, version, prefix]):
                raise PreferenceConflict('Inventory cursor changed')
            offset = int(prefix)
        items = view['items']
        next_offset = offset + limit
        next_cursor = (f'{next_offset}.' + digest([str(self.repo.user_id), group, version, str(next_offset)])
                       if next_offset < len(items) else None)
        view['items'] = items[offset:next_offset]
        view['paths'] = {path: asdict(spec) for path, spec in PATHS.items() if group is None or path.split('.')[0] == group}
        return ManagementCard(card_id=uuid4(), revision=self.conversation.revision,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=10), inventory=view,
            next_cursor=next_cursor, group=group, **kwargs)

    async def prepare(self, args, *, content):
        try:
            with self.session.begin_nested():
                row = self.row()
                if row is None:
                    return ManagementResult(status='FAILED', error_code='MEMORY_DISABLED')
                if isinstance(args, ListPreferences):
                    return ManagementResult(status='LISTED', card=self.make_card(row.preferences, group=args.group,
                        cursor=args.cursor, limit=args.limit, status='listed'))
                if args.evidence not in content:
                    return ManagementResult(status='FAILED', error_code='INVALID_EVIDENCE',
                        validation_error={'field': 'evidence', 'message': 'Evidence must be a verbatim excerpt from the current user input'})
                command = args.model_dump(exclude_unset=True, mode='json', exclude={'intent', 'evidence', 'old_value'})
                if args.action != 'add' and args.old_value is not None:
                    value = args.old_value.model_dump(exclude_unset=True) if hasattr(args.old_value, 'model_dump') else args.old_value
                    items = [item for item in inventory(row.preferences)['items'] if item['path'] == args.path and item['value'] == value]
                    if len(items) != 1:
                        return ManagementResult(status='FAILED', error_code='PREFERENCE_NOT_FOUND')
                    command.update(item_id=items[0]['id'], expected_revision=items[0]['revision'])
                mutation = TypeAdapter(Mutation).validate_python(command)
                return self.prepare_command(row.preferences, mutation, inventory_revision(row.preferences))
        except LegacyReviewRequired:
            return ManagementResult(status='FAILED', error_code='LEGACY_REVIEW_REQUIRED')
        except PreferenceConflict:
            return ManagementResult(status='FAILED', error_code='PREFERENCE_CONFLICT')
        except ValueError as exc:
            return ManagementResult(status='FAILED', error_code='INVALID_PREFERENCE', validation_error={'message': str(exc)})
        except SQLAlchemyError:
            return ManagementResult(status='FAILED', error_code='PREFERENCES_UNAVAILABLE')

    def prepare_command(self, raw, command, revision):
        after, outcome = execute_mutation(raw, command, inventory_version=revision)
        before_value = next((item['value'] for item in inventory(raw)['items'] if item['id'] == getattr(command, 'item_id', None)), None)
        after_value = None
        if command.action != 'delete' or getattr(command, 'remove_fields', None):
            if command.path == 'nextTrip':
                after_value = after.get('nextTrip')
            elif command.action == 'add':
                after_value = command.model_dump(mode='json')['value']
            elif outcome == 'unchanged':
                after_value = before_value
            else:
                old_rows = values_at(raw, command.path)[0]
                after_value = next((value for value in values_at(after, command.path)[0] if value not in old_rows), before_value)
        return ManagementResult(status='UNCHANGED' if outcome == 'unchanged' else 'NEEDS_CONFIRMATION',
            card=self.make_card(raw, group=command.path.split('.')[0], command=command, before=before_value,
                                after=after_value, status='unchanged' if outcome == 'unchanged' else 'pending'))

    def reference_context(self, *, before):
        if not self.enabled or before is None:
            return None
        payload = ConversationTurnRecord.response_payload
        query = select(payload[CARD], payload[RESOLUTION]).join(MessageRecord,
            MessageRecord.message_id == ConversationTurnRecord.message_id).where(
            ConversationTurnRecord.conversation_id == self.conversation.conversation_id,
            payload.is_not(None), MessageRecord.memory_seq < before).order_by(MessageRecord.memory_seq.desc()).limit(1)
        try:
            with self.session.begin_nested():
                row = self.session.execute(query).first()
                if row is None or row[0] is None or self.repo.read_subset(()) is None:
                    return None
                card = ManagementCard.model_validate(row[1] or row[0])
                if card.expires_at <= datetime.now(timezone.utc) or card.revision != self.conversation.revision - 1:
                    return None
                return {'group': card.group, 'next_cursor': card.next_cursor,
                        'items': [{'position': index, 'path': item.path, 'item_id': item.id, 'expected_revision': item.revision}
                                  for index, item in enumerate(card.inventory.items, 1)]}
        except SQLAlchemyError:
            return None

    def receipt_card(self, card_id):
        payload = ConversationTurnRecord.response_payload
        receipt = self.session.scalar(select(ConversationTurnRecord).where(
            ConversationTurnRecord.conversation_id == self.conversation.conversation_id,
            payload[CARD]['card_id'].astext == str(card_id)))
        if receipt is None or self.repo.user_id is None or self.conversation.user_id != self.repo.user_id:
            raise StaleTurn('Preference card does not belong to this conversation')
        return receipt, ManagementCard.model_validate(receipt.response_payload.get(RESOLUTION) or receipt.response_payload[CARD])

    def action(self, action, revision):
        _, card = self.receipt_card(action.card_id)
        row = self.row()
        if row is None:
            return ManagementResult(status='FAILED', error_code='MEMORY_DISABLED')
        if action.refresh:
            return ManagementResult(status='LISTED', card=self.make_card(row.preferences, group=card.group, status='listed'))
        if card.revision != revision:
            return ManagementResult(status='FAILED', error_code='PREFERENCE_CONFLICT')
        try:
            # Lists can be reopened from chat history. Each action checks its
            # saved profile snapshot before creating a current proposal.
            if action.cursor:
                return ManagementResult(status='LISTED', card=self.make_card(row.preferences, group=card.group, cursor=action.cursor, status='listed'))
            if card.status == 'pending':
                raise PreferenceConflict('Confirm or cancel the current proposal first')
            if action.legacy_note is not None:
                note = action.legacy_note
                visible = card.inventory.legacy_rows.get(note.group, [])
                if note.index >= len(visible):
                    raise PreferenceConflict('Note is outside this card')
                note = note.model_copy(update={'value': note.value.strip()}) if note.value is not None else note
                _, outcome = change_legacy_note(row.preferences, **note.model_dump(), expected_revision=card.inventory.revision)
                if outcome == 'unchanged':
                    return ManagementResult(status='UNCHANGED', card=self.make_card(row.preferences, group=card.group,
                        status='unchanged'))
                return ManagementResult(status='NEEDS_CONFIRMATION', card=self.make_card(row.preferences, group=card.group,
                    status='pending', legacy_note=note, before=visible[note.index], after=note.value))
            if action.legacy_resolution is not None:
                resolution = action.legacy_resolution
                if not any((PATHS[path].overlay or 'Next trip') == resolution.group for path in card.inventory.review_paths):
                    raise PreferenceConflict('Legacy group is outside this card')
                resolve_overlay(row.preferences, **resolution.model_dump(mode='json'), expected_revision=card.inventory.revision)
                return ManagementResult(status='NEEDS_CONFIRMATION', card=self.make_card(row.preferences, group=card.group,
                    status='pending', legacy_resolution=resolution))
            if action.command.path not in card.inventory.paths:
                raise PreferenceConflict('Preference path is outside this card')
            if action.command.action != 'add' and not any(item.id == action.command.item_id and item.path == action.command.path
                and item.revision == action.command.expected_revision for item in card.inventory.items):
                raise PreferenceConflict('Preference selection is outside this card')
            return self.prepare_command(row.preferences, action.command, card.inventory.path_revisions[action.command.path])
        except (ValueError, PreferenceConflict):
            return ManagementResult(status='FAILED', error_code='PREFERENCE_CONFLICT')

    def commit(self, card):
        row = self.row(lock=True)
        if row is None:
            return card.model_copy(update={'status': 'conflict'}), False, 'MEMORY_DISABLED'
        try:
            if card.legacy_note is not None:
                updated, outcome = change_legacy_note(row.preferences, **card.legacy_note.model_dump(),
                                                      expected_revision=card.inventory.revision)
            elif card.legacy_resolution is not None:
                updated = resolve_overlay(row.preferences, **card.legacy_resolution.model_dump(mode='json'), expected_revision=card.inventory.revision)
                outcome = 'applied'
            else:
                updated, outcome = execute_mutation(row.preferences, card.command, inventory_version=card.inventory.path_revisions[card.command.path])
        except ValueError:
            return card.model_copy(update={'status': 'conflict'}), False, 'PREFERENCE_CONFLICT'
        row.preferences = updated
        result = self.make_card(updated, group=card.group, status='confirmed' if outcome == 'applied' else 'unchanged')
        return result.model_copy(update={'card_id': card.card_id}), outcome == 'applied', None

    def answer(self, answer, revision):
        receipt, card = self.receipt_card(answer.proposal_id)
        if card.status != 'pending':
            return card, False, 'PREFERENCE_ALREADY_RESOLVED'
        changed = False
        error = None
        if card.expires_at <= datetime.now(timezone.utc):
            card = card.model_copy(update={'status': 'expired'})
        elif card.revision != revision or self.conversation.revision != revision + 1:
            card = card.model_copy(update={'status': 'conflict'})
            error = 'PREFERENCE_CONFLICT'
        elif answer.decision == 'cancel':
            card = card.model_copy(update={'status': 'cancelled'})
        else:
            card, changed, error = self.commit(card)
        receipt.response_payload = {**receipt.response_payload, RESOLUTION: card.model_dump(mode='json')}
        return card, changed, error
