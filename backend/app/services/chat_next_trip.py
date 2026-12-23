"""Offer a saved future trip during a new destination consultation."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4
import json

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from ai.agents.destination.catalog import AREA_CITIES, area_key
from ai.workflows.destination.next_trip import NextTripOffer, fresh_preview, apply_preview
from ai.workflows.turns import DestinationConsultation, StaleTurn, TurnResult
from ai.workflows.request_updates import Change, RequestPatch, apply_changes, recommendation_request
from app.db.models import ConversationTurnRecord
from app.repositories.profile_preferences import ProfilePreferences
from app.services.travel_preferences import retrieval_items, digest

OFFER = '_next_trip_offer'
RESOLUTION = '_next_trip_resolution'


class ChatNextTrip:
    def __init__(self, session, user_id, conversation, *, enabled):
        self.session = session
        self.repo = ProfilePreferences(session, user_id)
        self.conversation = conversation
        self.enabled = enabled and user_id is not None
        self.proposal = None

    def source(self, *, lock=False):
        raw = self.repo.read_subset(('nextTrip',), lock=lock) if self.enabled else None
        if raw is None:
            return None
        data = retrieval_items(raw, ('nextTrip',))
        return data[0] if data else None

    def prepare(self, context, request, *, action, args):
        if (not self.enabled or action not in {'itinerary_planning', 'destination_recommendation'}
            or context.previous is not None or context.request_id is not None or context.trip_id is not None or context.question is not None
            or getattr(args, 'destination_action', 'none') != 'none'
            or request.destination.city or request.destination.province or request.destination.country
            or request.destination.candidate_cities or request.destination.preferred_areas
            or (context.consultation and (context.consultation.resolved or context.consultation.next_trip_disposition))):
            return None
        try:
            with self.session.begin_nested():
                item = self.source()
                if item is None:
                    return None
                preview = fresh_preview(item['value'], context.current_date)
                if not preview:
                    return None
                if request.trip.start_date or request.trip.end_date or request.trip.duration_days:
                    preview.update(start_date=None, end_date=None, duration_days=None, months=[])
                if request.travelers.adults is not None or request.travelers.children is not None:
                    preview.update(adults=None, children=None)
                consultation = context.consultation or DestinationConsultation()
                card = NextTripOffer(offer_id=uuid4(), revision=self.conversation.revision,
                    expires_at=datetime.now(timezone.utc) + timedelta(minutes=10), **preview)
                self.proposal = {'card': card.model_dump(mode='json'), 'request_digest': digest(request.model_dump(mode='json')),
                    'source_id': item['id'], 'source_revision': item['revision'], 'episode_id': str(consultation.episode_id),
                    'action': action, 'args': args.model_dump(mode='json')}
                return TurnResult(request, planning=False, consultation=consultation,
                    reply='Bạn muốn tiếp tục chuyến đi dự kiến hay xem gợi ý khác?', next_trip_offer=card)
        except SQLAlchemyError:
            return None

    def answer(self, request, consultation, answer, revision, current_date, *, available=None):
        payload = ConversationTurnRecord.response_payload
        receipt = self.session.scalar(select(ConversationTurnRecord).where(
            ConversationTurnRecord.conversation_id == self.conversation.conversation_id,
            payload[OFFER]['card']['offer_id'].astext == str(answer.offer_id)))
        if receipt is None or self.repo.user_id is None or consultation is None:
            raise StaleTurn('Next trip offer does not belong to this draft')
        proposal = receipt.response_payload[OFFER]
        card = NextTripOffer.model_validate(proposal['card'])
        if (consultation.next_trip_disposition or receipt.response_payload.get(RESOLUTION)
            or card.revision != revision or self.conversation.revision != revision + 1
            or proposal['episode_id'] != str(consultation.episode_id)):
            raise StaleTurn('Next trip offer changed')
        status = 'declined'
        if card.expires_at <= datetime.now(timezone.utc):
            status = 'expired'
        elif proposal['request_digest'] != digest(request.model_dump(mode='json')):
            status = 'stale'
        elif answer.decision == 'continue':
            item = self.source(lock=True)
            preview = fresh_preview(item['value'], current_date) if item else None
            if (not item or item['id'] != proposal['source_id'] or item['revision'] != proposal['source_revision'] or not preview
                or (card.months and card.months != preview['months'])):
                status = 'stale'
            else:
                destinations = card.destinations
                if available is not None:
                    destinations = [AREA_CITIES[key] for name in destinations if (key := area_key(name)) in available]
                if card.destinations and len(destinations) != len(card.destinations):
                    status = 'stale'
                else:
                    request = apply_preview(request, card, current_date=current_date)
                    status = 'continued'
                if status == 'continued' and len(destinations) == 1:
                    request = apply_changes(request, RequestPatch(changes=[Change(path='destination.city',
                        value_json=json.dumps(destinations[0]), decision='SPECIFIED')]), current_date=current_date)
                elif status == 'continued' and destinations:
                    request = apply_changes(request, RequestPatch(changes=[Change(path='destination.candidate_cities',
                        value_json=json.dumps(destinations), decision='SPECIFIED')]), current_date=current_date)
        card.status = status
        consultation.next_trip_disposition = status
        receipt.response_payload = {**receipt.response_payload, RESOLUTION: card.model_dump(mode='json')}
        return request, consultation, card, proposal['action'], proposal['args']
