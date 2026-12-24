"""Owner-only operations and the limited workspace permission for invited members."""
from datetime import datetime, timezone
from hashlib import sha256
from random import Random
from uuid import uuid5

from fastapi import HTTPException
from pydantic import HttpUrl, ValidationError
from sqlalchemy import delete, exists, func, or_, select

from ai.agents.destination.catalog import AREA_CITIES, area_key
from app.db.models import (ConversationRecord, PlaceRecord, TripLinkRecord, TripMemberRecord,
                           TripRecord, WorkflowRequestRecord)
from app.models.workspace import Activity, CatalogPrice, Workspace, WorkspaceView, validate_photo
from app.repositories.artifacts import ArtifactRepository
from app.repositories.workflows import TripRepository, try_chat_turn_lock
from shared.contracts import Itinerary
from shared.errors import ApplicationError
from shared.planning_endpoints import VIRTUAL_IDS


def token_hash(token):
    return sha256(token.encode('ascii')).hexdigest()


def resolve_link(session, token, kind):
    query = select(TripLinkRecord).where(
        TripLinkRecord.token_hash == token_hash(token), TripLinkRecord.kind == kind,
        TripLinkRecord.expires_at > func.now())
    if kind == 'invite':
        query = query.with_for_update()
    link = session.scalar(query)
    if link is None:
        raise ApplicationError('not_found', 'Link not found or expired')
    return link


def catalog_photo(photos):
    """First displayable catalog photo as (url, attribution)."""
    for photo in photos if isinstance(photos, list) else [photos]:
        if not isinstance(photo, dict) or not isinstance(photo.get('url'), str):
            continue
        credits = photo.get('attributions')
        attribution = (' · '.join(value for value in credits if isinstance(value, str)) or None
                       if isinstance(credits, list) else None)
        if photo['url'].startswith('data:'):
            try:
                return validate_photo(photo['url']), attribution
            except ValueError:
                continue
        try:
            url = HttpUrl(photo['url'])
        except ValidationError:
            continue
        host = (url.host or '').rstrip('.')
        if host != 'googleapis.com' and not host.endswith('.googleapis.com'):
            return url, attribution
    return None


def catalog_image(photos):
    photo = catalog_photo(photos)
    return photo[0] if photo else None


def itinerary_cover_urls(session, trips):
    candidates_by_trip = {}
    for trip, payload in trips:
        stops = {activity['place_id'] for day in payload['days'] for activity in day.get('activities', [])
                 if activity.get('place_id')} - VIRTUAL_IDS
        areas = {area_key(part) for part in (trip.destination or '').split(',')} & AREA_CITIES.keys()
        candidates_by_trip[trip.trip_id] = (stops, areas)
    place_ids = set().union(*(stops for stops, _ in candidates_by_trip.values()))
    area_ids = set().union(*(areas for _, areas in candidates_by_trip.values()))
    if not place_ids and not area_ids:
        return {}
    rows = session.execute(select(PlaceRecord.place_id, PlaceRecord.area_id, PlaceRecord.photos).where(
        or_(PlaceRecord.place_id.in_(place_ids), PlaceRecord.area_id.in_(area_ids)),
        PlaceRecord.source.is_distinct_from('mock'), PlaceRecord.place_id.not_in(VIRTUAL_IDS),
        PlaceRecord.photos.is_not(None),
    ))
    photos = {}
    area_places = {}
    for row in rows:
        if photo := catalog_photo(row.photos):
            photos[row.place_id] = str(photo[0]), photo[1]
            area_places.setdefault(row.area_id, set()).add(row.place_id)
    covers = {}
    for trip_id, (stops, areas) in candidates_by_trip.items():
        candidates = stops & photos.keys() or set().union(*(area_places.get(area, ()) for area in areas))
        if candidates:
            # Keep the random choice stable between fetches and independent of row order.
            covers[trip_id] = photos[Random(trip_id.int).choice(sorted(candidates))]
    return covers


def fill_place_details(session, data, *, generated):
    items = [*data.activities, *data.ideas]
    ids = {item.place_id for item in items if item.place_id}
    if not ids:
        return
    rows = session.execute(select(
        PlaceRecord.place_id, PlaceRecord.name, PlaceRecord.photos, PlaceRecord.category,
        PlaceRecord.primary_taxonomy, PlaceRecord.price, PlaceRecord.source,
    ).where(PlaceRecord.place_id.in_(ids)))
    places = {row.place_id: row for row in rows}
    for item in items:
        place = places.get(item.place_id)
        if not place:
            continue
        if generated and isinstance(item, Activity):
            item.name = place.name
        if place.source == 'mock':
            continue
        if item.image is None:
            item.image = catalog_image(place.photos)
        category = (place.category or '').strip() or (place.primary_taxonomy or '').strip()
        if not item.category and category and len(category) <= 250:
            item.category = category
        if not isinstance(item, Activity) or item.price is not None:
            continue
        if not isinstance(place.price, dict):
            continue
        try:
            price = CatalogPrice.model_validate({key: place.price.get(key) for key in CatalogPrice.model_fields})
        except ValidationError:
            continue
        item.catalog_price = price
        item.currency = price.currency
        if price.min == price.max:
            item.price = price.min


def workspace_view(session, trip):
    # The generated schedule is immutable. Only an explicit activities edit
    # creates a manual override. Notes alone must not freeze the AI schedule.
    data = Workspace.model_validate(trip.workspace)
    generated = 'activities' not in trip.workspace
    if generated:
        repository = ArtifactRepository(session, trip.user_id)
        if trip.saved_itinerary_id is not None:
            accepted = repository.accepted_itinerary_for_trip(trip.trip_id, artifact_id=trip.saved_itinerary_id)
            artifact = accepted[0] if accepted else None
        else:
            artifact = repository.latest_itinerary_for_trip(trip.trip_id)
        if artifact:
            itinerary = Itinerary.model_validate(artifact.payload)
            for day in itinerary.days:
                for seq, activity in enumerate(day.activities):
                    data.activities.append(Activity(
                        id=uuid5(artifact.artifact_id, f'{day.day}:{seq}'), day=day.day,
                        place_id=activity.place_id, name=activity.place_id,
                        start_time=activity.start_time, end_time=activity.departure_time))
    fill_place_details(session, data, generated=generated)
    data.activities.sort(key=lambda item: (item.day, item.start_time or ''))
    return WorkspaceView(**data.model_dump(), trip_id=trip.trip_id, revision=trip.workspace_revision,
                         has_activity_overrides=not generated)


class WorkspaceRepository(TripRepository):
    def accessible(self, trip_id, *, edit=False, owner_only=False):
        allowed = TripRecord.user_id == self.user_id
        if not owner_only:
            allowed = allowed | exists().where(TripMemberRecord.trip_id == TripRecord.trip_id,
                                               TripMemberRecord.user_id == self.user_id)
        query = select(TripRecord).where(TripRecord.trip_id == trip_id, allowed)
        if edit:
            query = query.with_for_update()
        trip = self.session.scalar(query)
        if trip is None:
            raise ApplicationError('not_found', 'Trip not found')
        return trip

    def list_trips(self, scope, archived, limit, offset):
        query = select(TripRecord)
        if scope == 'library':
            member = exists().where(TripMemberRecord.trip_id == TripRecord.trip_id,
                                    TripMemberRecord.user_id == self.user_id)
            query = query.where(((TripRecord.user_id == self.user_id) | member), TripRecord.is_chat_draft.is_(False))
        elif scope == 'shared':
            query = query.join(TripMemberRecord).where(TripMemberRecord.user_id == self.user_id)
        else:
            query = query.where(TripRecord.user_id == self.user_id)
        query = query.where(TripRecord.archived_at.is_not(None) if archived else TripRecord.archived_at.is_(None))
        return self.session.scalars(query.order_by(TripRecord.updated_at.desc(), TripRecord.trip_id)
                                    .limit(limit).offset(offset)).all()

    def update(self, trip_id, body):
        trip = self.accessible(trip_id, edit=True, owner_only=True)
        changes = body.model_dump(exclude_unset=True)
        if not changes or ('archived' in changes and changes['archived'] is None):
            raise HTTPException(422, 'Specify trip changes')
        if 'archived' in changes:
            trip.archived_at = datetime.now(timezone.utc) if changes.pop('archived') else None
        for field, value in changes.items():
            setattr(trip, field, str(value) if field == 'cover_url' and value else value)
        if trip.start_date and trip.end_date and trip.end_date < trip.start_date:
            raise HTTPException(422, 'End date precedes start date')
        self.session.flush()
        return trip

    def edit_workspace(self, trip_id, body):
        trip = self.accessible(trip_id, edit=True)
        if trip.workspace_revision != body.expected_revision:
            raise HTTPException(409, 'Workspace changed. Reload before editing.')
        fields = body.model_fields_set - {'expected_revision', 'reset_activities'}
        if body.reset_activities and 'activities' in fields:
            raise HTTPException(422, 'Cannot replace and reset activities together')
        if not fields and not body.reset_activities:
            raise HTTPException(422, 'Specify a workspace section')
        updates = body.model_dump(mode='json', include=fields)
        ids = {item['place_id'] for section in ('ideas', 'activities')
               for item in updates.get(section, []) if item['place_id']}
        if ids and ids != set(self.session.scalars(select(PlaceRecord.place_id).where(
                PlaceRecord.place_id.in_(ids), PlaceRecord.source.is_distinct_from('mock')))):
            raise HTTPException(422, 'Unknown place')
        workspace = trip.workspace | updates
        if body.reset_activities:
            workspace.pop('activities', None)
        trip.workspace = workspace
        trip.workspace_revision += 1
        self.session.flush()
        return workspace_view(self.session, trip)

    def duplicate(self, trip_id):
        trip = self.trip(trip_id)
        data = workspace_view(self.session, trip)
        return self.create(title=trip.title, destination=trip.destination, start_date=trip.start_date,
            end_date=trip.end_date, travelers=trip.travelers, budget=trip.budget, currency=trip.currency,
            cover_url=trip.cover_url, workspace=data.model_dump(mode='json', include=set(Workspace.model_fields)))

    def remove(self, trip_id):
        trip = self.accessible(trip_id, edit=True, owner_only=True)
        linked = (ConversationRecord.trip_id == trip_id, ConversationRecord.user_id == self.user_id)
        if self.session.bind is not None and self.session.bind.dialect.name == 'postgresql':
            # A supplemental search can release its row locks between checkpoints.
            ids = self.session.scalars(select(ConversationRecord.conversation_id).where(*linked))
            if any(not try_chat_turn_lock(self.session, chat_id) for chat_id in ids):
                raise HTTPException(409, 'A chat turn is still being processed')
        # Remove receipts and episode references before cascading through requests.
        self.session.execute(delete(ConversationRecord).where(*linked))
        self.session.delete(trip)
        self.session.flush()

    def requests(self, trip_id, limit, offset):
        self.trip(trip_id)
        return self.session.scalars(select(WorkflowRequestRecord)
            .where(WorkflowRequestRecord.trip_id == trip_id)
            .order_by(WorkflowRequestRecord.created_at.desc(), WorkflowRequestRecord.request_id)
            .limit(limit).offset(offset)).all()
