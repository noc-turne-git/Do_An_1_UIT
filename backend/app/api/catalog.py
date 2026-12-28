"""Public place catalog and account-scoped saved places and profile."""
from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, HttpUrl
from sqlalchemy.orm import Session

from app.api.auth import get_current_user_id
from app.db.models import PlaceRecord
from app.db.session import get_session
from app.models.workspace import Input, Label
from app.repositories.place_catalog import get_public_place
from app.repositories.saved_places import SavedPlaces, filtered_places
from ai.schemas.favorite_places import Note
from app.repositories.profile_preferences import ProfilePreferences
from app.services.travel_preferences import METADATA, PreferenceConflict, inventory, patch_profile, execute_mutation, resolve_overlay
from shared.travel_preferences import Mutation, PATHS, object_value
from dataclasses import asdict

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


class PlaceIndexView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    place_id: str
    area_id: str | None
    name: str
    address: str | None
    latitude: float | None
    longitude: float | None
    primary_taxonomy: str | None
    category: str | None
    taxonomy_tags: list[str] | None
    types: list[str] | None


@router.get('/places/index', response_model=list[PlaceIndexView])
def place_index(session: DB):
    """Every public place without photos, prices or descriptions, for map search and area names."""
    columns = [getattr(PlaceRecord, name) for name in PlaceIndexView.model_fields]
    return session.execute(filtered_places(None, None, None).with_only_columns(*columns).where(
        PlaceRecord.business_status.is_distinct_from('CLOSED_PERMANENTLY')).order_by(PlaceRecord.place_id)).all()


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
    travel_preferences: dict

    @classmethod
    def from_row(cls, row):
        raw = object_value(row.preferences)
        return cls(id=row.id, first_name=row.first_name, last_name=row.last_name,
                   full_name=row.full_name, avatar_url=row.avatar_url,
                   preferences={key: val for key, val in raw.items() if key != METADATA},
                   travel_preferences={**inventory(raw), 'paths': {key: asdict(spec) for key, spec in PATHS.items()}})


class ProfilePatch(Input):
    first_name: Label | None = None
    last_name: Label | None = None
    full_name: Label | None = None
    avatar_url: HttpUrl | None = None
    preferences: dict | None = None
    preferences_patch: dict | None = None
    expected_preferences_revision: str | None = None


@router.get('/profile', response_model=ProfileView)
def profile(user: User, session: DB):
    row = ProfilePreferences(session, user).get()
    if row is None:
        raise HTTPException(404, 'Profile not found')
    return ProfileView.from_row(row)


@router.patch('/profile', response_model=ProfileView)
def update_profile(body: ProfilePatch, user: User, session: DB):
    row = ProfilePreferences(session, user).get(lock=True)
    if row is None:
        raise HTTPException(404, 'Profile not found')
    changes = body.model_dump(exclude_unset=True, mode='json')
    patch = changes.pop('preferences_patch', None)
    revision = changes.pop('expected_preferences_revision', None)
    if (not changes and not patch) or ('preferences' in changes and (
            changes['preferences'] is None or 'preferences_patch' in body.model_fields_set)):
        raise HTTPException(422, 'Invalid profile update')
    replacement = 'preferences' in changes
    preferences = changes.pop('preferences', None) if replacement else patch
    if preferences is not None:
        try:
            row.preferences = patch_profile(row.preferences, preferences,
                                            expected_revision=revision, replacement=replacement)
        except PreferenceConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
    for field, value in changes.items():
        setattr(row, field, value)
    if 'full_name' not in changes and {'first_name', 'last_name'} & changes.keys():
        row.full_name = ' '.join(filter(None, (row.first_name, row.last_name))) or None
    session.flush()
    view = ProfileView.from_row(row)
    session.commit()
    return view


class PreferenceEdit(Input):
    command: Mutation
    inventory_revision: str | None = None


@router.post('/profile/travel-preferences', response_model=ProfileView)
def edit_travel_preferences(body: PreferenceEdit, user: User, session: DB):
    row = ProfilePreferences(session, user).get(lock=True)
    if row is None:
        raise HTTPException(404, 'Profile not found')
    try:
        row.preferences, _ = execute_mutation(row.preferences, body.command, inventory_version=body.inventory_revision)
    except PreferenceConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    session.flush()
    result = ProfileView.from_row(row)
    session.commit()
    return result


class OverlayResolution(Input):
    group: str
    selected: dict[str, list]
    expected_revision: str


@router.post('/profile/travel-preferences/resolve-overlay', response_model=ProfileView)
def resolve_legacy_preferences(body: OverlayResolution, user: User, session: DB):
    row = ProfilePreferences(session, user).get(lock=True)
    if row is None:
        raise HTTPException(404, 'Profile not found')
    try:
        row.preferences = resolve_overlay(row.preferences, **body.model_dump())
    except PreferenceConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    session.flush()
    result = ProfileView.from_row(row)
    session.commit()
    return result
