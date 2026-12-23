"""Contracts for the long-term travel-preference business tool and chat cards."""
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from shared.travel_preferences import (AddPreference, Group, Mutation, NextTrip, NextTripFields,
                                       OtherValue, Path, validate_value)

TOOL_NAME = 'manage_travel_preferences'


class ToolModel(BaseModel):
    model_config = ConfigDict(extra='forbid')


class ListPreferences(ToolModel):
    action: Literal['list']
    group: Group | None = None
    cursor: str | None = Field(default=None, max_length=256)
    limit: int = Field(default=10, ge=1, le=20, strict=True)


class ProfileIntent(ToolModel):
    intent: Literal['profile']
    evidence: str = Field(min_length=1, max_length=10000)


class AddTravelPreference(AddPreference, ProfileIntent):
    pass


class Selection(ProfileIntent):
    path: Path
    old_value: str | OtherValue | NextTrip | None = None
    item_id: str | None = Field(default=None, min_length=1, max_length=64)
    expected_revision: str | None = Field(default=None, min_length=1, max_length=64)

    @model_validator(mode='after')
    def check_selection(self):
        if self.old_value is not None:
            if self.item_id is not None or self.expected_revision is not None:
                raise ValueError('Use one selector')
            value = self.old_value.model_dump(exclude_unset=True) if isinstance(self.old_value, BaseModel) else self.old_value
            validate_value(self.path, value)
        elif self.item_id is None or self.expected_revision is None:
            raise ValueError('A typed old value or item ID and revision is required')
        return self


class UpdateTravelPreference(Selection):
    action: Literal['update']
    value: str | OtherValue | NextTripFields

    @model_validator(mode='after')
    def check_value(self):
        if self.path == 'nextTrip':
            if not isinstance(self.value, NextTripFields) or not self.value.model_fields_set:
                raise ValueError('Expected a nextTrip patch')
        else:
            validate_value(self.path, self.value.model_dump() if isinstance(self.value, BaseModel) else self.value)
        return self


class DeleteTravelPreference(Selection):
    action: Literal['delete']
    remove_fields: list[Literal['description', 'destination', 'destinations', 'dateMode', 'startDate', 'endDate',
                                'flexibleDays', 'flexibleMonths', 'adults', 'children', 'infants', 'pets']] = Field(default_factory=list)


TravelPreferenceArgs = Annotated[ListPreferences | AddTravelPreference | UpdateTravelPreference | DeleteTravelPreference,
                                 Field(discriminator='action')]


class PreferenceItem(ToolModel):
    path: Path
    value: str | OtherValue | NextTrip
    id: str
    revision: str


class Inventory(ToolModel):
    items: list[PreferenceItem]
    review_paths: list[Path]
    legacy_values: dict[Path, list[str | OtherValue | NextTrip]]
    legacy_rows: dict[str, list[str]] = Field(default_factory=dict)
    revision: str
    path_revisions: dict[Path, str]
    paths: dict


class LegacyResolution(ToolModel):
    group: Literal['Travel party', 'Budget', 'Accommodation', 'Food', 'Interests', 'Next trip']
    selected: dict[Path, list[str | OtherValue | NextTrip]]


class LegacyNoteChange(ToolModel):
    group: Literal['Travel party', 'Budget', 'Accommodation', 'Food', 'Interests']
    index: int = Field(ge=0, lt=20, strict=True)
    value: str | None = Field(min_length=1, max_length=2000)


class ManagementCard(ToolModel):
    card_id: UUID
    revision: int
    expires_at: datetime
    inventory: Inventory
    group: Group | None = None
    next_cursor: str | None = None
    command: Mutation | None = None
    legacy_resolution: LegacyResolution | None = None
    legacy_note: LegacyNoteChange | None = None
    before: str | OtherValue | NextTrip | None = None
    after: str | OtherValue | NextTrip | None = None
    status: Literal['listed', 'pending', 'confirmed', 'cancelled', 'expired', 'conflict', 'unchanged']


class ManagementAnswer(ToolModel):
    proposal_id: UUID
    decision: Literal['confirm', 'cancel']


class ManagementAction(ToolModel):
    card_id: UUID
    command: Mutation | None = None
    legacy_resolution: LegacyResolution | None = None
    legacy_note: LegacyNoteChange | None = None
    refresh: bool = False
    cursor: str | None = None

    @model_validator(mode='after')
    def check_action(self):
        if sum([self.command is not None, self.legacy_resolution is not None,
                self.legacy_note is not None, self.refresh, self.cursor is not None]) != 1:
            raise ValueError('Choose a mutation, refresh, or page')
        return self


class ManagementResult(ToolModel):
    status: Literal['LISTED', 'NEEDS_CONFIRMATION', 'UNCHANGED', 'FAILED']
    card: ManagementCard | None = None
    error_code: str | None = None
    validation_error: dict | None = None
