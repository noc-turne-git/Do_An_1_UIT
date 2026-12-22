"""Saved Places tool arguments and the server-owned chat card contract."""
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

TOOL_NAME = 'manage_favorite_places'
Mutation = Literal['add', 'update', 'delete']
CardStatus = Literal['pending', 'confirmed', 'cancelled', 'expired', 'conflict']
Label = Annotated[str, Field(min_length=1, max_length=250)]


def validate_note(value: str) -> str:
    if not value.strip() or '\x00' in value or len(value.encode('utf-8')) > 2000:
        raise ValueError('Use a nonblank note of at most 500 characters and 2000 UTF-8 bytes')
    return value


Note = Annotated[str, Field(max_length=500), AfterValidator(validate_note)]


class FavoriteModel(BaseModel):
    model_config = ConfigDict(extra='forbid')


class ById(FavoriteModel):
    place_id: Label


class ByReference(FavoriteModel):
    reference_id: Label


class ByName(FavoriteModel):
    name: Label
    area_id: Label | None = None


class AddFavorite(FavoriteModel):
    action: Literal['add']
    target: ById | ByReference | ByName
    note: Note | None = None


class UpdateFavorite(FavoriteModel):
    action: Literal['update']
    target: ById | ByReference | ByName
    note: Note | None


class DeleteFavorite(FavoriteModel):
    action: Literal['delete']
    target: ById | ByReference | ByName


class FavoriteFilter(FavoriteModel):
    q: Label | None = None
    area_id: Label | None = None
    category: Label | None = None


class ListFavorites(FavoriteModel):
    action: Literal['list']
    filter: FavoriteFilter = Field(default_factory=FavoriteFilter)
    limit: int = Field(default=5, ge=1, le=10, strict=True)
    offset: int = Field(default=0, ge=0, le=2147483647, strict=True)


FavoriteArgs = Annotated[AddFavorite | UpdateFavorite | DeleteFavorite | ListFavorites, Field(discriminator='action')]


class FavoriteAnswer(FavoriteModel):
    confirmation_id: UUID
    decision: Literal['confirm', 'cancel']


class FavoriteCard(FavoriteModel):
    confirmation_id: UUID
    action: Mutation
    place_name: str
    current_note: str | None
    proposed_note: str | None
    expires_at: datetime
    revision: int
    status: CardStatus = 'pending'


class FavoriteProposal(FavoriteModel):
    card: FavoriteCard
    place_id: str
    expected_revision: UUID | None

    @model_validator(mode='after')
    def check_revision(self):
        if (self.card.action == 'add') != (self.expected_revision is None):
            raise ValueError('Update and delete require the revision of the saved place')
        return self


class FavoriteChoice(FavoriteModel):
    reference_id: str
    place_id: str
    name: str
    area_id: str | None


class FavoriteItem(FavoriteModel):
    place_id: str
    name: str
    area_id: str | None
    category: str | None
    saved_at: datetime
    updated_at: datetime
    revision: UUID
    note: str | None


class FavoriteList(FavoriteModel):
    status: Literal['LISTED'] = 'LISTED'
    items: list[FavoriteItem]
    next_offset: int | None
    filter: FavoriteFilter
    limit: int


class FavoritePending(FavoriteModel):
    status: Literal['NEEDS_CONFIRMATION'] = 'NEEDS_CONFIRMATION'
    proposal: FavoriteProposal


class FavoriteNeedsInput(FavoriteModel):
    status: Literal['NEEDS_INPUT'] = 'NEEDS_INPUT'
    choices: list[FavoriteChoice] = Field(default_factory=list, max_length=5)
    saved_only: bool = True


class FavoriteUnchanged(FavoriteModel):
    status: Literal['UNCHANGED'] = 'UNCHANGED'
    outcome: Literal['already_saved', 'unchanged']
    place_name: str


class FavoriteFailure(FavoriteModel):
    status: Literal['FAILED'] = 'FAILED'
    error_code: str
    validation_error: dict | None = None


FavoriteResult = Annotated[
    FavoriteList | FavoritePending | FavoriteNeedsInput | FavoriteUnchanged | FavoriteFailure,
    Field(discriminator='status'),
]
