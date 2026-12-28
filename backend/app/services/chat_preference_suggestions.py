"""Trip-local proposal persistence and confirmation. Profile data stays outside agent inputs."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy import or_, select, text
from sqlalchemy.exc import SQLAlchemyError

from ai.agents.destination.catalog import area_key
from ai.schemas.place_contracts import InterestOption
from ai.workflows.planning.travel_preference_suggestions import (MAPPING_VERSION, SuggestionCard, SuggestionCardView, mapping_for, suggestions,
                                                                  apply_suggestions)
from ai.workflows.turns import StaleTurn
from app.db.models import TripRecord, PlaceRecord, ConversationTurnRecord
from app.repositories.profile_preferences import ProfilePreferences
from app.repositories.place_catalog import AREA_FILTER, CAFE_LABEL, HOTEL_AREA_FILTER, _compatible_models
from app.services.travel_preferences import digest, item_key, retrieval_items
from shared.taxonomy import SERVICE_TYPES
from shared.travel_preferences import INTEREST_LABELS

INTEREST_PATHS = ('wrappingUp.activities', 'foodPreferences.restaurants')
RETRIEVAL_PATHS = ('accommodation.styles', 'foodPreferences.restaurants', 'wrappingUp.activities')


class ChatPreferenceSuggestions:
    def __init__(self, session, user_id, conversation, *, enabled, place_agent):
        self.session = session
        self.repo = ProfilePreferences(session, user_id)
        self.conversation = conversation
        self.enabled = enabled and user_id is not None
        self.place_agent = place_agent
        self.card = None

    def trip(self, trip_id):
        return self.session.scalar(select(TripRecord).where(TripRecord.trip_id == trip_id,
            TripRecord.user_id == self.repo.user_id).with_for_update().execution_options(populate_existing=True))

    def source(self, *, lock=False):
        return self.repo.read_subset(('accommodation', 'foodPreferences', 'wrappingUp', 'personalizationMemories'), lock=lock) if self.enabled else None

    def supported(self, request, scope, mapping):
        if getattr(self.place_agent, 'catalog', None) is None:
            return False
        area = area_key(request.destination.city or request.destination.province or '')
        settings = getattr(self.place_agent, 'settings', None)
        if scope == 'lodging':
            model = getattr(settings, 'place_embedding_model', None)
            if not model:
                return False
            hotel_type = 'resort_hotel' if mapping == 'Resorts' else 'budget_hotel'
            # Use the same hotel and model-compatibility predicates as the catalog provider.
            query = text(f"""SELECT EXISTS (SELECT 1 FROM public.places WHERE {HOTEL_AREA_FILTER}
                AND taxonomy_tags @> ARRAY['hotel']::text[] AND types @> ARRAY[CAST(:hotel_type AS text)] AND embedding IS NOT NULL
                AND embedding_model = ANY(CAST(:models AS text[])))
                AND NOT EXISTS (SELECT 1 FROM public.places WHERE {HOTEL_AREA_FILTER}
                    AND embedding IS NOT NULL AND (embedding_model IS NULL OR embedding_model <> ALL(CAST(:models AS text[]))))""")
            return bool(self.session.scalar(query, {'area_id': area, 'hotel_type': hotel_type, 'models': _compatible_models(model)}))
        condition = PlaceRecord.taxonomy_tags.any(mapping)
        if mapping in SERVICE_TYPES:
            condition = or_(condition, PlaceRecord.types.overlap(list(SERVICE_TYPES[mapping])),
                            text('lower(ltrim(description)) LIKE :cafe_label').bindparams(cafe_label=CAFE_LABEL + '%'))
        query = select(PlaceRecord.place_id).where(text(AREA_FILTER).bindparams(area_id=area),
            PlaceRecord.source.is_distinct_from('mock'), PlaceRecord.business_status.is_distinct_from('CLOSED_PERMANENTLY'),
            or_(PlaceRecord.rating.is_(None), PlaceRecord.rating >= max(3, getattr(settings, 'place_min_rating', 3))),
            condition).limit(1)
        return self.session.scalar(query) is not None

    def search_interests(self):
        """Saved activities and food tastes the user can pick for a read-only place search.

        Food is one option next to activities, and one option per taste when no activity is saved.
        """
        try:
            with self.session.begin_nested():
                raw = self.source()
        except SQLAlchemyError:
            return []
        options = {path: [] for path in INTEREST_PATHS}
        for item in retrieval_items(raw, INTEREST_PATHS) if raw else ():
            path, value = item['path'], item['value']
            mapped = mapping_for(path, value)
            options[path].append(InterestOption(
                id=item_key(path, value), categories=[mapped[1]] if mapped else [],
                label=value['text'] if isinstance(value, dict) else INTEREST_LABELS[value]))
        activities, food = (options[path] for path in INTEREST_PATHS)
        if activities and food:
            food = [InterestOption(id='foodPreferences', label=f"Ăn uống ({', '.join(item.label for item in food)})",
                                   categories=list(dict.fromkeys(tag for item in food for tag in item.categories)))]
        return [*activities, *food]

    def candidates(self, request, raw, dispositions):
        values = retrieval_items(raw, RETRIEVAL_PATHS)
        return suggestions(request, values, dispositions=dispositions,
            supported=lambda scope, mapping: self.supported(request, scope, mapping))

    def offer(self, run, request):
        if not self.enabled or getattr(self.place_agent, 'catalog', None) is None or not run.state.destination_episode:
            return None
        try:
            with self.session.begin_nested() as savepoint:
                raw = self.source()
                if raw is None:
                    return None
                current = self.session.scalar(select(TripRecord.preference_ledger).where(
                    TripRecord.trip_id == run.state.trip_id, TripRecord.user_id == self.repo.user_id)) or {}
                if current.get('resume'):
                    return None
                items = self.candidates(request, raw, current.get('dispositions', {}))
                if not items:
                    return None
                trip = self.trip(run.state.trip_id)
                if trip is None:
                    savepoint.rollback()
                    return None
                ledger = dict(trip.preference_ledger or {})
                active = ledger.get('active')
                if active:
                    card = SuggestionCard.model_validate(active['card'])
                    if card.expires_at > datetime.now(timezone.utc) and active['conversation_id'] != str(self.conversation.conversation_id):
                        savepoint.rollback()
                        return None
                    if card.expires_at > datetime.now(timezone.utc) and active['request_digest'] == digest(request.model_dump(mode='json')):
                        if card.workflow_id == run.state.request_id and card.revision == self.conversation.revision:
                            self.card = card
                            return card.offer_id
                items = [item for item in items if item.option_id not in ledger.get('dispositions', {})]
                if ledger.get('resume') or not items:
                    savepoint.rollback()
                    return None
                card = SuggestionCard(offer_id=uuid4(), trip_id=run.state.trip_id, workflow_id=run.state.request_id,
                    episode_id=run.state.destination_episode.episode_id, revision=self.conversation.revision,
                    expires_at=datetime.now(timezone.utc) + timedelta(minutes=10), items=items)
                ledger['active'] = {'card': card.model_dump(mode='json'), 'conversation_id': str(self.conversation.conversation_id),
                    'request_digest': digest(request.model_dump(mode='json')), 'mapping_version': MAPPING_VERSION}
                trip.preference_ledger = ledger
                self.card = card
                return card.offer_id
        except SQLAlchemyError:
            return None

    def answer(self, run, request, answer, revision, input_id, current_date):
        if self.repo.user_id is None or run is None or run.preference_offer_id != answer.offer_id:
            raise StaleTurn('Suggestion is not bound to this workflow')
        trip = self.trip(run.state.trip_id)
        ledger = dict(trip.preference_ledger or {}) if trip else {}
        active = ledger.get('active')
        if active is None or active['conversation_id'] != str(self.conversation.conversation_id):
            raise StaleTurn('Suggestion is no longer active')
        card = SuggestionCard.model_validate(active['card'])
        if card.offer_id != answer.offer_id or card.revision != revision or self.conversation.revision != revision + 1:
            raise StaleTurn('Suggestion revision changed')
        if card.workflow_id != run.state.request_id or card.episode_id != run.state.destination_episode.episode_id:
            raise StaleTurn('Suggestion belongs to a different episode')
        selected = set(answer.option_ids)
        if not selected <= {item.option_id for item in card.items}:
            raise StaleTurn('Unknown suggestion option')
        dispositions = dict(ledger.get('dispositions', {}))
        status = 'skipped'
        if card.expires_at <= datetime.now(timezone.utc):
            status = 'expired'
        elif active['request_digest'] != digest(request.model_dump(mode='json')) or active['mapping_version'] != MAPPING_VERSION:
            status = 'stale'
        elif answer.decision == 'apply':
            raw = self.source(lock=True)
            valid = {item.option_id: item for item in self.candidates(request, raw, dispositions)} if raw is not None else {}
            items = [item for item in card.items if item.option_id in selected]
            if any(valid.get(item.option_id) != item for item in items):
                status = 'stale'
            else:
                try:
                    request = apply_suggestions(request, items, current_date=current_date)
                except ValueError as exc:
                    raise StaleTurn(str(exc)) from exc
                status = 'applied' if len(items) == len(card.items) else 'partially_applied'
        if status in {'applied', 'partially_applied', 'skipped'}:
            dispositions.update({item.option_id: 'accepted' if item.option_id in selected else 'declined' for item in card.items})
        ledger.pop('active', None)
        ledger['dispositions'] = dispositions
        card.status = status
        for item in card.items:
            item.status = dispositions.get(item.option_id, 'stale') if status not in {'stale', 'expired'} else 'stale'
        payload = ConversationTurnRecord.response_payload
        receipt = self.session.scalar(select(ConversationTurnRecord).where(
            ConversationTurnRecord.conversation_id == self.conversation.conversation_id,
            payload['assistant']['trip_preference_suggestion_card']['offer_id'].astext == str(card.offer_id)))
        if receipt is not None:
            receipt.response_payload = {**receipt.response_payload, '_trip_preference_suggestion_resolution': SuggestionCardView.from_card(card).model_dump(mode='json')}
        ledger['resume'] = {'input_id': str(input_id), 'conversation_id': str(self.conversation.conversation_id),
                            'card': card.model_dump(mode='json')}
        trip.preference_ledger = ledger
        return request, card

    def resume(self, run, input_id):
        if run is None:
            return None
        trip = self.trip(run.state.trip_id)
        marker = (trip.preference_ledger or {}).get('resume') if trip else None
        if marker and marker['input_id'] == str(input_id):
            return SuggestionCard.model_validate(marker['card'])
        return None

    def finish(self, run, input_id):
        trip = self.trip(run.state.trip_id)
        ledger = dict(trip.preference_ledger or {}) if trip else {}
        if ledger.get('resume', {}).get('input_id') == str(input_id):
            ledger.pop('resume')
            trip.preference_ledger = ledger
