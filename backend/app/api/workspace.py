"""Trip management, editable workspace, exports and expiring access links."""
from datetime import datetime, timedelta, timezone
from secrets import token_urlsafe
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import exists, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.api.auth import get_current_user_id
from app.api.workflows import RequestView, SavedTripListItem, list_saved_trips
from app.api.catalog import PlaceView
from app.db.models import NotificationRecord, PlaceRecord, ProfileRecord, TripLinkRecord, TripMemberRecord, TripRecord
from app.db.session import get_session
from app.models.workspace import Input, TripPatch, TripView, WorkspacePatch, WorkspaceView
from app.repositories.workspace import WorkspaceRepository, resolve_link, token_hash, workspace_view

router = APIRouter(prefix='/api/v1', tags=['Trips'])
User = Annotated[UUID, Depends(get_current_user_id)]
DB = Annotated[Session, Depends(get_session)]
Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0)]


class NotificationView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    notification_id: UUID
    trip_id: UUID
    message: str
    created_at: datetime
    read_at: datetime | None


@router.get('/notifications')
def list_notifications(user: User, session: DB, unread: bool = False, limit: Limit = 50, offset: Offset = 0):
    own = select(NotificationRecord).where(NotificationRecord.user_id == user)
    pending = own.where(NotificationRecord.read_at.is_(None))
    count = session.scalar(select(func.count()).select_from(pending.subquery()))
    can_open = exists().where(TripRecord.trip_id == NotificationRecord.trip_id, TripRecord.user_id == user) | (
        exists().where(TripMemberRecord.trip_id == NotificationRecord.trip_id, TripMemberRecord.user_id == user))
    rows = session.execute((pending if unread else own).add_columns(can_open.label('can_open')).order_by(
        NotificationRecord.created_at.desc(), NotificationRecord.notification_id).limit(limit).offset(offset))
    return dict(unread_count=count, items=[
        {**NotificationView.model_validate(row).model_dump(), 'can_open': allowed} for row, allowed in rows
    ])


@router.patch('/notifications/{notification_id}/read', status_code=204)
def read_notification(notification_id: UUID, user: User, session: DB):
    row = session.scalar(select(NotificationRecord).where(
        NotificationRecord.notification_id == notification_id, NotificationRecord.user_id == user).with_for_update())
    if row is None:
        raise HTTPException(404, 'Notification not found')
    if row.read_at is None:
        row.read_at = datetime.now(timezone.utc)
        session.flush()




@router.get('/trips', response_model=list[TripView] | list[SavedTripListItem])
def list_trips(user: User, session: DB, archived: bool = False, scope: Literal['own', 'shared', 'library'] = 'own',
               limit: Limit = 50, offset: Offset = 0, saved_only: bool = False):
    if saved_only:
        return list_saved_trips(session, user, limit=limit, offset=offset)
    return WorkspaceRepository(session, user).list_trips(scope, archived, limit, offset)


@router.patch('/trips/{trip_id}', response_model=TripView)
def update_trip(trip_id: UUID, body: TripPatch, user: User, session: DB):
    return WorkspaceRepository(session, user).update(trip_id, body)


@router.delete('/trips/{trip_id}', status_code=204)
def delete_trip(trip_id: UUID, user: User, session: DB):
    WorkspaceRepository(session, user).remove(trip_id)


@router.post('/trips/{trip_id}/duplicate', response_model=TripView, status_code=201)
def duplicate_trip(trip_id: UUID, user: User, session: DB):
    return WorkspaceRepository(session, user).duplicate(trip_id)


@router.get('/trips/{trip_id}/requests', response_model=list[RequestView])
def list_requests(trip_id: UUID, user: User, session: DB, limit: Limit = 50, offset: Offset = 0):
    return WorkspaceRepository(session, user).requests(trip_id, limit, offset)


@router.get('/trips/{trip_id}/workspace', response_model=WorkspaceView)
def get_workspace(trip_id: UUID, user: User, session: DB):
    trip = WorkspaceRepository(session, user).accessible(trip_id)
    return workspace_view(session, trip)


@router.patch('/trips/{trip_id}/workspace', response_model=WorkspaceView)
def update_workspace(trip_id: UUID, body: WorkspacePatch, user: User, session: DB):
    return WorkspaceRepository(session, user).edit_workspace(trip_id, body)


@router.get('/trips/{trip_id}/map')
def trip_map(trip_id: UUID, user: User, session: DB):
    trip = WorkspaceRepository(session, user).accessible(trip_id)
    data = workspace_view(session, trip)
    ids = {item.place_id for item in [*data.ideas, *data.activities] if item.place_id}
    places = session.scalars(select(PlaceRecord).where(PlaceRecord.place_id.in_(ids))
                             .order_by(PlaceRecord.place_id)).all()
    mapped = {row.place_id: PlaceView.model_validate(row) for row in places
              if row.latitude is not None and row.longitude is not None}
    details = {}
    for row in places:
        if row.source == 'mock':
            continue
        duration = row.visit_duration
        minutes = duration.get('typical_minutes') if isinstance(duration, dict) else None
        details[row.place_id] = dict(rating=row.rating,
            minutes=minutes if type(minutes) is int and minutes > 0 else None)
    return dict(places=mapped, place_details=details, revision=data.revision, missing_coordinates=sorted(ids - mapped.keys()),
                ideas=[item.place_id for item in data.ideas if item.place_id in mapped],
                activities=[dict(day=item.day, place_id=item.place_id, start_time=item.start_time,
                                 end_time=item.end_time) for item in data.activities if item.place_id in mapped])


@router.get('/trips/{trip_id}/export')
def export_trip(trip_id: UUID, user: User, session: DB, response: Response):
    trip = WorkspaceRepository(session, user).trip(trip_id)
    response.headers['Content-Disposition'] = f'attachment; filename="trip-{trip_id}.json"'
    return {'trip': TripView.model_validate(trip), 'workspace': workspace_view(session, trip)}


class LinkCreate(Input):
    kind: Literal['view', 'invite']
    expires_in_hours: int = Field(default=168, ge=1, le=720)


class LinkView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    link_id: UUID
    kind: str
    created_at: datetime
    expires_at: datetime


class LinkToken(Input):
    token: str = Field(pattern=r'^[a-zA-Z0-9_-]{43}$')


@router.post('/trips/{trip_id}/links', status_code=201)
def create_link(trip_id: UUID, body: LinkCreate, user: User, session: DB, response: Response):
    trip = WorkspaceRepository(session, user).trip(trip_id)
    if body.kind == 'invite':
        session.add(NotificationRecord(user_id=user, trip_id=trip_id,
            message=f"Invite link created for {trip.title or 'your trip'}."))
    token = token_urlsafe(32)
    row = TripLinkRecord(trip_id=trip_id, kind=body.kind, token_hash=token_hash(token),
                         expires_at=datetime.now(timezone.utc) + timedelta(hours=body.expires_in_hours))
    session.add(row)
    session.flush()
    response.headers['Cache-Control'] = 'no-store'
    # A frontend can carry the token in the URL fragment and POST it in the body.
    return {**LinkView.model_validate(row).model_dump(), 'token': token}


@router.get('/trips/{trip_id}/links', response_model=list[LinkView])
def list_links(trip_id: UUID, user: User, session: DB):
    WorkspaceRepository(session, user).trip(trip_id)
    return session.scalars(select(TripLinkRecord).where(TripLinkRecord.trip_id == trip_id)
                           .order_by(TripLinkRecord.created_at.desc())).all()


@router.delete('/trips/{trip_id}/links/{link_id}', status_code=204)
def revoke_link(trip_id: UUID, link_id: UUID, user: User, session: DB):
    WorkspaceRepository(session, user).trip(trip_id)
    link = session.scalar(select(TripLinkRecord).where(
        TripLinkRecord.trip_id == trip_id, TripLinkRecord.link_id == link_id).with_for_update())
    if link is None:
        raise HTTPException(404, 'Link not found')
    session.delete(link)
    session.flush()


@router.post('/shared-trips/view')
def view_shared_trip(body: LinkToken, session: DB, response: Response):
    link = resolve_link(session, body.token, 'view')
    trip = session.get(TripRecord, link.trip_id)
    if trip is None:
        raise HTTPException(404, 'Trip not found')
    data = workspace_view(session, trip)
    response.headers['Cache-Control'] = 'no-store'
    return dict(title=trip.title, destination=trip.destination, start_date=trip.start_date,
                end_date=trip.end_date, cover_url=trip.cover_url,
                activities=[item.model_dump(include={'name', 'place_id', 'day', 'start_time', 'end_time'})
                            for item in data.activities])


@router.post('/shared-trips/join', response_model=TripView)
def accept_invitation(body: LinkToken, user: User, session: DB):
    link = resolve_link(session, body.token, 'invite')
    trip = session.get(TripRecord, link.trip_id)
    if trip.user_id == user:
        raise HTTPException(409, 'Already the owner')
    joined = session.scalar(insert(TripMemberRecord).values(trip_id=trip.trip_id, user_id=user)
                            .on_conflict_do_nothing().returning(TripMemberRecord.user_id))
    if joined:
        session.add(NotificationRecord(user_id=trip.user_id, trip_id=trip.trip_id,
            message=f"A traveler joined {trip.title or 'your trip'}."))
        session.add(NotificationRecord(user_id=user, trip_id=trip.trip_id,
            message=f"You joined {trip.title or 'a trip'}."))
    session.delete(link)
    session.flush()
    return trip


@router.get('/trips/{trip_id}/members')
def list_members(trip_id: UUID, user: User, session: DB):
    trip = WorkspaceRepository(session, user).accessible(trip_id)
    member_ids = select(TripMemberRecord.user_id).where(TripMemberRecord.trip_id == trip_id)
    records = session.scalars(select(ProfileRecord).where(
        (ProfileRecord.id == trip.user_id) | ProfileRecord.id.in_(member_ids)).order_by(ProfileRecord.id))
    return [dict(user_id=row.id, full_name=row.full_name, avatar_url=row.avatar_url,
                 owner=row.id == trip.user_id) for row in records]


@router.get('/trips/{trip_id}/invite-candidates')
def invite_candidates(trip_id: UUID, user: User, session: DB, q: str = Query('', max_length=100),
                      limit: Limit = 20, offset: Offset = 0):
    WorkspaceRepository(session, user).accessible(trip_id, owner_only=True)
    member_ids = select(TripMemberRecord.user_id).where(TripMemberRecord.trip_id == trip_id)
    name = func.coalesce(func.nullif(func.trim(ProfileRecord.full_name), ''),
                         func.nullif(func.trim(func.concat_ws(' ', ProfileRecord.first_name, ProfileRecord.last_name)), ''))
    query = select(ProfileRecord.id, name.label('full_name'), ProfileRecord.avatar_url).where(
        ProfileRecord.id != user, ProfileRecord.id.not_in(member_ids), name.is_not(None))
    if q.strip():
        query = query.where(func.lower(name).contains(q.strip().lower(), autoescape=True))
    records = session.execute(query.order_by(func.lower(name), ProfileRecord.id).limit(limit).offset(offset))
    return [dict(user_id=row.id, full_name=row.full_name, avatar_url=row.avatar_url) for row in records]


class MemberInvite(Input):
    user_id: UUID


@router.post('/trips/{trip_id}/members', status_code=204)
def invite_member(trip_id: UUID, body: MemberInvite, user: User, session: DB):
    trip = WorkspaceRepository(session, user).trip(trip_id)
    if body.user_id == user:
        raise HTTPException(409, 'Already the owner')
    if session.get(ProfileRecord, body.user_id) is None:
        raise HTTPException(404, 'User not found')
    joined = session.scalar(insert(TripMemberRecord).values(trip_id=trip_id, user_id=body.user_id)
                            .on_conflict_do_nothing().returning(TripMemberRecord.user_id))
    if joined:
        session.add(NotificationRecord(user_id=joined, trip_id=trip_id,
            message=f"You were invited to {trip.title or 'a trip'} and can now edit it."))
        session.flush()


@router.delete('/trips/{trip_id}/members/{member_id}', status_code=204)
def remove_member(trip_id: UUID, member_id: UUID, user: User, session: DB):
    trip = WorkspaceRepository(session, user).accessible(trip_id, edit=True, owner_only=member_id != user)
    member = session.get(TripMemberRecord, (trip.trip_id, member_id))
    if member is None:
        raise HTTPException(404, 'Member not found')
    session.add(NotificationRecord(user_id=trip.user_id if user == member_id else member_id, trip_id=trip_id,
        message=("A traveler left " if user == member_id else "You were removed from ") + (trip.title or 'a trip') + '.'))
    session.delete(member)
    session.flush()
