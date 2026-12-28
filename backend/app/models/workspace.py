"""Validated API and JSONB contracts for user-edited trip data."""
from base64 import b64decode
from datetime import date, datetime
from typing import Annotated, Literal, Self
from uuid import UUID, uuid4

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, HttpUrl, StringConstraints, model_validator

Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=250, pattern=r'^[^\x00]+$')]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=5000, pattern=r'^[^\x00]+$')]
Clock = Annotated[str, Field(pattern=r'^(?:[01]\d|2[0-3]):[0-5]\d$')]
Currency = Annotated[str, Field(pattern=r'^[A-Z]{3}$')]
Amount = Annotated[int, Field(strict=True, ge=0, le=2**63 - 1)]


class Input(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)


def validate_photo(value: str) -> str:
    header, _, payload = value.partition(',')
    signatures = {
        'data:image/png;base64': b'\x89PNG\r\n\x1a\n',
        'data:image/jpeg;base64': b'\xff\xd8\xff',
        'data:image/webp;base64': b'RIFF',
    }
    if header not in signatures or len(payload) > 349528:
        raise ValueError('Expected a PNG, JPEG or WebP photo up to 256 KB')
    raw = b64decode(payload, validate=True)
    if len(raw) > 256 * 1024 or not raw.startswith(signatures[header]):
        raise ValueError('Invalid photo')
    if raw.startswith(b'RIFF') and raw[8:12] != b'WEBP':
        raise ValueError('Invalid WebP photo')
    return value


Photo = HttpUrl | Annotated[str, AfterValidator(validate_photo)]


class TripCreate(Input):
    title: Label | None = None
    destination: Label | None = None
    start_date: date | None = None
    end_date: date | None = None
    budget: Amount | None = None
    currency: Currency = 'VND'
    travelers: list[Label] = Field(default_factory=list, max_length=100)
    cover_url: Photo | None = None

    @model_validator(mode='after')
    def dates(self) -> Self:
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValueError('End date precedes start date')
        return self


class TripPatch(TripCreate):
    archived: bool | None = None


class TripView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    trip_id: UUID
    user_id: UUID
    title: str | None
    destination: str | None
    start_date: date | None
    end_date: date | None
    budget: int | None
    currency: str
    travelers: list[str]
    cover_url: str | None
    suggested_cover_url: str | None = Field(default=None, exclude_if=lambda value: value is None)
    cover_attribution: str | None = None
    archived_at: datetime | None
    created_at: datetime
    updated_at: datetime
    workspace_revision: int
    conversation_id: UUID | None = Field(default=None, exclude_if=lambda value: value is None)


class TripWorkspaceDetails(BaseModel):
    destination: str | None = None
    travelers: int | None = None
    budget_total_vnd: int | None = None
    interests: list[str] = Field(default_factory=list)
    pace: str | None = None
    transport_modes: list[str] = Field(default_factory=list)
    constraints: list[str] = Field(default_factory=list)
    place_coordinates: dict[str, tuple[float, float]] = Field(default_factory=dict)


class ItineraryPresentation(BaseModel):
    place_names: dict[str, str]
    place_images: dict[str, str] = Field(default_factory=dict, exclude_if=lambda value: not value)
    details: TripWorkspaceDetails | None = Field(default=None, exclude_if=lambda value: value is None)
    cost_breakdown: dict | None = Field(default=None, exclude_if=lambda value: value is None)


class Item(Input):
    id: UUID = Field(default_factory=uuid4)


class Note(Item):
    text: Text


class Preference(Note):
    status: Literal['suggested', 'accepted', 'dismissed'] = 'accepted'


class Idea(Item):
    name: Label
    place_id: Label | None = None
    category: Label | None = None
    image: Photo | None = None
    price: Amount | None = None
    currency: Currency = 'VND'
    favorite: bool = False


class CatalogPrice(Input):
    min: Amount
    max: Amount
    currency: Currency
    price_status: Literal['ESTIMATED', 'VERIFIED_FREE', 'ESTIMATED_FREE']

    @model_validator(mode='after')
    def valid_range(self) -> Self:
        if self.min > self.max or (self.max == 0) != (self.price_status in {'VERIFIED_FREE', 'ESTIMATED_FREE'}):
            raise ValueError('Invalid catalog price range')
        return self


class Activity(Idea):
    catalog_price: CatalogPrice | None = None
    day: int = Field(ge=1, le=366)
    start_time: Clock | None = None
    end_time: Clock | None = None
    comments: list[Note] = Field(default_factory=list, max_length=100)

    @model_validator(mode='after')
    def time_slot(self) -> Self:
        if (self.start_time is None) != (self.end_time is None):
            raise ValueError('Both times are required for timed activities')
        if self.start_time and self.end_time <= self.start_time:
            raise ValueError('End time must be after start time')
        return self


class Workspace(Input):
    ideas: list[Idea] = Field(default_factory=list, max_length=500)
    notes: list[Note] = Field(default_factory=list, max_length=200)
    preferences: list[Preference] = Field(default_factory=list, max_length=200)
    activities: list[Activity] = Field(default_factory=list, max_length=1000)

    @model_validator(mode='after')
    def unique_items(self) -> Self:
        for items in (self.ideas, self.notes, self.preferences, self.activities,
                      *(activity.comments for activity in self.activities)):
            if len({item.id for item in items}) != len(items):
                raise ValueError('Duplicate item IDs')
        return self


class WorkspacePatch(Workspace):
    expected_revision: int = Field(ge=0)
    reset_activities: bool = False


class WorkspaceView(Workspace):
    revision: int
    trip_id: UUID
    has_activity_overrides: bool = False
