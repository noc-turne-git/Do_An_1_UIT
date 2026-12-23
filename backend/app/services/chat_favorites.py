"""Saved-place reads and receipt-bound chat interactions."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

from sqlalchemy import String, select, or_
from sqlalchemy.exc import SQLAlchemyError

from ai.logging import log_execution
from ai.schemas.favorite_places import (
    AddFavorite, ById, ByName, FavoriteCard, FavoriteChoice, FavoriteFailure, FavoriteItem,
    FavoriteList, FavoriteNeedsInput, FavoritePending, FavoriteProposal, FavoriteUnchanged, ListFavorites,
)
from ai.schemas.place_contracts import PlaceDetailField
from ai.workflows.turns import StaleTurn
from app.db.models import ConversationTurnRecord, MessageRecord
from app.repositories.place_catalog import get_public_place, lookup_place_identities
from app.repositories.saved_places import SavedPlaces

PRIVATE_TURN = '_favorite_turn'
PROPOSAL = '_favorite_proposal'
CHOICES = '_favorite_choices'
CHOICES_SAVED_ONLY = '_favorite_choices_saved_only'
PAGE = '_favorite_page'
RESOLUTION = '_favorite_resolution'


def latest_favorite_context(session, conversation, *, before):
    payload = ConversationTurnRecord.response_payload
    query = select(*(payload[key].label(key) for key in (CHOICES, CHOICES_SAVED_ONLY, PAGE))).join(
        MessageRecord, MessageRecord.message_id == ConversationTurnRecord.message_id).where(
        ConversationTurnRecord.conversation_id == conversation.conversation_id,
        payload.is_not(None), MessageRecord.memory_seq < before)
    row = session.execute(query.order_by(MessageRecord.memory_seq.desc()).limit(1)).mappings().first()
    return {key: value for key, value in row.items() if value is not None} if row is not None else {}


def chat_history_rows(session, conversation, limit=12):
    turn = ConversationTurnRecord
    payload = turn.response_payload
    private = select(turn.input_id).where(
        turn.conversation_id == conversation.conversation_id, or_(payload[PRIVATE_TURN].as_boolean().is_(True), payload['_travel_preferences_turn'].as_boolean().is_(True)),
        (turn.message_id == MessageRecord.message_id)
        | (payload['assistant']['message_id'].astext == MessageRecord.message_id.cast(String)))
    return list(session.scalars(select(MessageRecord).where(
        MessageRecord.conversation_id == conversation.conversation_id, ~private.exists())
        .order_by(MessageRecord.created_at.desc(), MessageRecord.message_id.desc()).limit(limit)))


class ChatFavorites:
    def __init__(self, session, user_id, conversation, *, enabled):
        self.repo = SavedPlaces(session, user_id)
        self.session = session
        self.conversation = conversation
        self.enabled = enabled and user_id is not None

    def matching_ids(self, candidate_ids):
        if not self.enabled or not candidate_ids:
            return frozenset()
        try:
            with self.session.begin_nested():
                return self.repo.matching_ids(candidate_ids) if self.repo.allowed() else frozenset()
        except SQLAlchemyError:
            log_execution(step='chat.favorites', event_type='favorite.lookup', phase='failed',
                          error='FAVORITES_UNAVAILABLE')
            return frozenset()

    def choice_context(self, receipt):
        choices = [FavoriteChoice.model_validate(choice) for choice in receipt.get(CHOICES, ())]
        if not self.enabled or not choices:
            return ()
        if receipt.get(CHOICES_SAVED_ONLY, True):
            ids = self.matching_ids([choice.place_id for choice in choices])
        else:
            try:
                with self.session.begin_nested():
                    ids = {choice.place_id for choice in choices
                           if get_public_place(self.session, choice.place_id)} if self.repo.allowed() else set()
            except SQLAlchemyError:
                ids = set()
        return tuple(choice for choice in choices if choice.place_id in ids)

    async def prepare(self, args, *, references, resolver, favorites):
        try:
            with self.session.begin_nested():
                result = await self._prepare(args, references, resolver, favorites)
        except SQLAlchemyError:
            result = FavoriteFailure(error_code='FAVORITES_UNAVAILABLE')
        log_execution(step='chat.favorites', event_type='favorite.tool', phase='prepared',
                      result={'action': args.action, 'status': result.status})
        return result

    async def _prepare(self, args, references, resolver, favorites):
        if not self.enabled or not self.repo.allowed():
            return FavoriteFailure(error_code='MEMORY_DISABLED')
        if isinstance(args, ListFavorites):
            rows = self.repo.list(**args.filter.model_dump(), limit=args.limit + 1, offset=args.offset)
            return FavoriteList(items=[FavoriteItem(
                place_id=place.place_id, name=place.name, category=place.category, area_id=place.area_id,
                saved_at=row.saved_at, updated_at=row.updated_at, revision=row.revision, note=row.note)
                for place, row in rows[:args.limit]],
                next_offset=args.offset + args.limit if len(rows) > args.limit else None,
                filter=args.filter, limit=args.limit)

        target = args.target
        if isinstance(target, ById):
            place_id = target.place_id
        elif isinstance(target, ByName):
            if resolver is None:
                return FavoriteFailure(error_code='FAVORITES_UNAVAILABLE')
            async def saved_lookup(name, *, area_id, limit):
                return lookup_place_identities(self.session, name, area_id=area_id, limit=limit,
                                               saved_by=self.repo.user_id)

            found = await resolver.resolve(SimpleNamespace(reference_id=None, place_name=target.name,
                area=target.area_id), references, [PlaceDetailField.ADDRESS],
                find_identities=None if isinstance(args, AddFavorite) else saved_lookup)
            if found.place_id is None:
                if found.result.status == 'FAILED':
                    return FavoriteFailure(error_code='FAVORITES_UNAVAILABLE')
                choices = found.result.choices or []
                return FavoriteNeedsInput(choices=[FavoriteChoice(
                    reference_id=c.reference_id, place_id=c.place_id, name=c.name, area_id=c.area_id)
                    for c in choices], saved_only=not isinstance(args, AddFavorite))
            else:
                place_id = found.place_id
        else:
            valid = {r.reference_id: r.place_id for r in (*references, *favorites)}
            if target.reference_id not in valid:
                return FavoriteFailure(error_code='INVALID_FAVORITE_REFERENCE',
                    validation_error={'field': 'target.reference_id', 'valid_reference_ids': list(valid)})
            place_id = valid[target.reference_id]
        place = get_public_place(self.session, place_id)
        saved = self.repo.get(place_id)
        if place is None or (saved is None and args.action != 'add'):
            return FavoriteFailure(error_code='FAVORITE_NOT_FOUND')
        if saved is not None and args.action == 'add':
            return FavoriteUnchanged(outcome='already_saved', place_name=place.name)
        note = getattr(args, 'note', None)
        if args.action == 'update' and saved.note == note:
            return FavoriteUnchanged(outcome='unchanged', place_name=place.name)
        return FavoritePending(proposal=FavoriteProposal(
            place_id=place_id, expected_revision=saved.revision if saved else None,
            card=FavoriteCard(confirmation_id=uuid4(), action=args.action, place_name=place.name,
                current_note=saved.note if saved else None, proposed_note=note,
                revision=self.conversation.revision, expires_at=datetime.now(timezone.utc) + timedelta(minutes=10))))

    def answer(self, answer, expected_revision):
        if self.repo.user_id is None or self.conversation.user_id != self.repo.user_id:
            raise StaleTurn('Favorite confirmation does not belong to this account')
        payload = ConversationTurnRecord.response_payload
        receipt = self.session.scalar(select(ConversationTurnRecord).where(
            ConversationTurnRecord.conversation_id == self.conversation.conversation_id,
            payload[PROPOSAL]['card']['confirmation_id'].astext == str(answer.confirmation_id)))
        if receipt is None:
            raise StaleTurn('Favorite confirmation does not belong to this conversation')
        proposal = FavoriteProposal.model_validate(receipt.response_payload[PROPOSAL])
        card = proposal.card
        resolved = receipt.response_payload.get(RESOLUTION)
        if resolved:
            return FavoriteCard.model_validate(resolved), False, 'FAVORITE_ALREADY_RESOLVED'
        error = None
        changed = False
        if card.expires_at <= datetime.now(timezone.utc):
            status, error = 'expired', 'CONFIRMATION_EXPIRED'
        elif expected_revision != card.revision or self.conversation.revision != card.revision + 1:
            status, error = 'conflict', 'FAVORITE_CONFLICT'
        elif answer.decision == 'cancel':
            status = 'cancelled'
        elif not self.enabled or not self.repo.allowed(lock=True):
            status, error = 'conflict', 'MEMORY_DISABLED'
        elif get_public_place(self.session, proposal.place_id) is None:
            status, error = 'conflict', 'FAVORITE_NOT_FOUND'
        else:
            if card.action == 'add':
                changed = self.repo.add(proposal.place_id, card.proposed_note)
                status = 'confirmed'
            elif card.action == 'update':
                changed = self.repo.update(proposal.place_id, card.proposed_note, proposal.expected_revision)
                status = 'confirmed' if changed else 'conflict'
            else:
                changed = self.repo.delete(proposal.place_id, proposal.expected_revision)
                status = 'confirmed' if changed else 'conflict'
            if status == 'conflict':
                error = 'FAVORITE_CONFLICT'
        result = card.model_copy(update={'status': status})
        receipt.response_payload = dict(receipt.response_payload, **{RESOLUTION: result.model_dump(mode='json')})
        log_execution(step='chat.favorites', event_type='favorite.answer', phase='staged',
                      result={'status': status, 'changed': changed, 'action': card.action})
        return result, changed, error
