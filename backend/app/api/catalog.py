"""Public place catalog and account-scoped saved places and profile."""
from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, HttpUrl
from sqlalchemy import case, func, literal, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from app.api.auth import get_current_user_id
from app.db.models import PlaceRecord, ProfileRecord
from app.db.session import get_session
from app.models.workspace import Input, Label
from app.repositories.place_catalog import get_public_place
from app.repositories.saved_places import SavedPlaces, filtered_places
from ai.schemas.favorite_places import Note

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
    updated_at: datetime
    revision: UUID
    note: str | None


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
    row = get_public_place(session, place_id)
    if row is None:
        raise HTTPException(404, 'Place not found')
    return row


@router.get('/saved-places', response_model=list[SavedPlaceView])
def saved_places(user: User, session: DB, q: Label | None = None, category: Label | None = None,
                 area_id: Label | None = None, limit: Limit = 50, offset: Offset = 0):
    rows = SavedPlaces(session, user).list(q=q, category=category, area_id=area_id, limit=limit, offset=offset)
    return [saved_view(place, saved) for place, saved in rows]


def saved_view(place, saved):
    return SavedPlaceView(**PlaceView.model_validate(place).model_dump(), saved_at=saved.saved_at,
                          updated_at=saved.updated_at, revision=saved.revision, note=saved.note)


@router.put('/saved-places/{place_id}', status_code=204)
def save_place(place_id: str, user: User, session: DB):
    get_place(place_id, session)
    SavedPlaces(session, user).add(place_id)
    session.commit()


@router.delete('/saved-places/{place_id}', status_code=204)
def unsave_place(place_id: str, user: User, session: DB):
    SavedPlaces(session, user).delete(place_id)
    session.commit()


class SavedPlacePatch(Input):
    note: Note | None
    expected_revision: UUID


@router.patch('/saved-places/{place_id}', response_model=SavedPlaceView)
def update_saved_place(place_id: str, body: SavedPlacePatch, user: User, session: DB):
    repo = SavedPlaces(session, user)
    saved = repo.get(place_id)
    if saved is None:
        raise HTTPException(404, 'Saved place not found')
    if not repo.update(place_id, body.note, body.expected_revision):
        raise HTTPException(409, 'Saved place changed')
    view = saved_view(get_place(place_id, session), repo.get(place_id))
    session.commit()
    return view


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
    preferences_patch: dict | None = None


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
    patch = changes.pop('preferences_patch', None)
    if (not changes and not patch) or ('preferences' in changes and (
            changes['preferences'] is None or 'preferences_patch' in body.model_fields_set)):
        raise HTTPException(422, 'Invalid profile update')
    for preferences in (changes.get('preferences'), patch):
        if preferences and 'longTermMemory' in preferences and type(preferences['longTermMemory']) is not bool:
            raise HTTPException(422, 'longTermMemory must be a boolean')
    if patch:
        # PostgreSQL combines concurrent top-level patch keys on the locked row.
        stored = case((func.jsonb_typeof(ProfileRecord.preferences) == 'object', ProfileRecord.preferences),
                      else_=literal({}, type_=JSONB))
        session.execute(update(ProfileRecord).where(ProfileRecord.id == user)
                        .values(preferences=stored.op('||')(literal(patch, type_=JSONB)))
                        .execution_options(synchronize_session=False))
        session.refresh(row)
    for field, value in changes.items():
        setattr(row, field, value)
    if 'full_name' not in changes and {'first_name', 'last_name'} & changes.keys():
        row.full_name = ' '.join(filter(None, (row.first_name, row.last_name))) or None
    session.flush()
    view = ProfileView.model_validate(row)
    session.commit()
    return view
