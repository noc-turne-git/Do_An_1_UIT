"""Public place catalog and account-scoped saved places and profile."""
from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, HttpUrl
from sqlalchemy import delete, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.api.auth import get_current_user_id
from app.db.models import PlaceRecord, ProfileRecord, SavedPlaceRecord
from app.db.session import get_session
from app.models.workspace import Input, Label

router = APIRouter(prefix='/api/v1', tags=['Catalog and profile'])
User = Annotated[UUID, Depends(get_current_user_id)]
DB = Annotated[Session, Depends(get_session)]
Limit = Annotated[int, Query(ge=1, le=250)]
Offset = Annotated[int, Query(ge=0)]


class PlaceView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    place_id: str
    name: str
    area_id: str | None
    description: str | None
    category: str | None
    types: list[str] | None
    primary_taxonomy: str | None
    taxonomy_tags: list[str] | None
    address: str | None
    google_maps_url: str | None
    rating: float | None
    user_rating_count: int | None
    business_status: str | None
    latitude: float | None
    longitude: float | None
    routing_latitude: float | None = None
    routing_longitude: float | None = None
    routing_label: str | None = None
    opening_hours: dict | list | None
    opening_hours_verified: bool | None
    photos: dict | list | None
    price: dict | list | None
    visit_duration: dict | list | None
    source: str | None


class SavedPlaceView(PlaceView):
    saved_at: datetime


def filtered_places(q, category, area_id):
    query = select(PlaceRecord).where(PlaceRecord.source.is_distinct_from('mock'))
    if q:
        query = query.where(or_(PlaceRecord.name.icontains(q, autoescape=True),
                                PlaceRecord.address.icontains(q, autoescape=True)))
    if category:
        query = query.where(or_(PlaceRecord.category == category, PlaceRecord.primary_taxonomy == category,
                                PlaceRecord.taxonomy_tags.any(category)))
    if area_id:
        query = query.where(PlaceRecord.area_id == area_id)
    return query


@router.get('/places', response_model=list[PlaceView])
def explore(session: DB, q: Label | None = None, category: Label | None = None, area_id: Label | None = None,
            min_rating: float = Query(default=0, ge=0, le=5), limit: Limit = 50, offset: Offset = 0):
    query = filtered_places(q, category, area_id).where(
        PlaceRecord.business_status.is_distinct_from('CLOSED_PERMANENTLY'))
    if min_rating:
        query = query.where(PlaceRecord.rating >= min_rating)
    return session.scalars(query.order_by(PlaceRecord.rating.desc().nulls_last(),
        PlaceRecord.user_rating_count.desc().nulls_last(), PlaceRecord.place_id).limit(limit).offset(offset)).all()


@router.get('/places/{place_id}', response_model=PlaceView)
def get_place(place_id: str, session: DB):
    row = session.get(PlaceRecord, place_id)
    if row is None or row.source == 'mock':
        raise HTTPException(404, 'Place not found')
    return row


@router.get('/saved-places', response_model=list[SavedPlaceView])
def saved_places(user: User, session: DB, q: Label | None = None, category: Label | None = None,
                 area_id: Label | None = None, limit: Limit = 50, offset: Offset = 0):
    query = filtered_places(q, category, area_id).join(SavedPlaceRecord).add_columns(SavedPlaceRecord.saved_at)
    rows = session.execute(query.where(SavedPlaceRecord.user_id == user)
        .order_by(SavedPlaceRecord.saved_at.desc(), PlaceRecord.place_id).limit(limit).offset(offset))
    return [SavedPlaceView(**PlaceView.model_validate(place).model_dump(), saved_at=saved_at)
            for place, saved_at in rows]


@router.put('/saved-places/{place_id}', status_code=204)
def save_place(place_id: str, user: User, session: DB):
    get_place(place_id, session)
    session.execute(insert(SavedPlaceRecord).values(user_id=user, place_id=place_id).on_conflict_do_nothing())


@router.delete('/saved-places/{place_id}', status_code=204)
def unsave_place(place_id: str, user: User, session: DB):
    session.execute(delete(SavedPlaceRecord).where(SavedPlaceRecord.user_id == user,
                                                  SavedPlaceRecord.place_id == place_id))


class ProfileView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    first_name: str | None
    last_name: str | None
    full_name: str | None
    avatar_url: str | None
    preferences: dict


class ProfilePatch(Input):
    first_name: Label | None = None
    last_name: Label | None = None
    full_name: Label | None = None
    avatar_url: HttpUrl | None = None
    preferences: dict | None = None


@router.get('/profile', response_model=ProfileView)
def profile(user: User, session: DB):
    row = session.get(ProfileRecord, user)
    if row is None:
        raise HTTPException(404, 'Profile not found')
    return row


@router.patch('/profile', response_model=ProfileView)
def update_profile(body: ProfilePatch, user: User, session: DB):
    row = profile(user, session)
    changes = body.model_dump(exclude_unset=True, mode='json')
    if not changes or ('preferences' in changes and changes['preferences'] is None):
        raise HTTPException(422, 'Invalid profile update')
    for field, value in changes.items():
        setattr(row, field, value)
    if 'full_name' not in changes and {'first_name', 'last_name'} & changes.keys():
        row.full_name = ' '.join(filter(None, (row.first_name, row.last_name))) or None
    session.flush()
    return row
