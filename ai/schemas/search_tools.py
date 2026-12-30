"""Contracts for read-only, standalone place searches in chat."""
from typing import Literal

from pydantic import Field, StrictBool, model_validator

from ai.schemas.place_contracts import (
    CHOICE_LIMIT, SEARCH_LIMIT, PlaceDetailsData, PlaceReference, PlaceSelector, SearchContext, SearchCriteria,
)
from shared.contracts import Model

TOOL_NAME = 'search_places'
DEFAULT_LIMIT = 5
DEFAULT_RADIUS_KM = 3.

DroppableCriterion = Literal['categories', 'name_query', 'semantic_query', 'min_price_vnd', 'max_price_vnd',
                             'min_rating', 'near', 'open_hours', 'use_preferences', 'sort_by']


class SearchPlacesArgs(SearchCriteria):
    near: PlaceSelector | None = Field(default=None, description='The known venue to search around.')
    continue_previous: Literal['more', 'refine'] | None = Field(
        default=None, description='Reuse the search_context criteria and override them with the set arguments. '
                                  'more skips the places already shown, refine may show them again.')
    drop_criteria: list[DroppableCriterion] | None = Field(
        default=None, min_length=1, description='Criteria of search_context that no longer apply.')

    @model_validator(mode='after')
    def droppable(self):
        if self.drop_criteria and self.continue_previous is None:
            raise ValueError('drop_criteria requires continue_previous')
        return self


class SearchHit(Model):
    """A catalog row that meets the hard filters, before ranking."""
    place: PlaceDetailsData
    embedded: StrictBool = False
    distance_km: float | None = Field(default=None, ge=0)


class SearchItem(Model):
    place: PlaceDetailsData
    distance_km: float | None = Field(default=None, ge=0)


class SearchDisplayItem(SearchItem):
    price_label: str
    category_label: str | None = None


class SearchPresentation(Model):
    text: str
    introduction: str
    items: list[SearchDisplayItem] = Field(default_factory=list, max_length=SEARCH_LIMIT)
    conclusion: str


SearchWarning = Literal[
    'EMBEDDING_UNAVAILABLE',    # The provider failed or timed out, so keywords ranked the places.
    'EMBEDDING_MISSING',        # No candidate has a comparable stored vector.
    'QUALITY_UNVERIFIED',       # semantic_query compares descriptions and proves nothing.
    'PREFERENCES_UNAVAILABLE',  # Guest, disabled memory or no mapped preference.
]


class SearchValidationError(Model):
    code: Literal['INVALID_PLACE_BINDING', 'INVALID_CRITERIA', 'NO_PREVIOUS_SEARCH',
                  'INVALID_INTEREST_SELECTION']
    field: str
    valid_reference_ids: list[str] = Field(default_factory=list)


class SearchPlacesResult(Model):
    status: Literal['COMPLETED', 'NO_RESULTS', 'NEEDS_INPUT', 'NEEDS_CHOICE', 'FAILED']
    mode: Literal['filter', 'keyword', 'hybrid'] = 'filter'
    items: list[SearchItem] = Field(default_factory=list, max_length=SEARCH_LIMIT)
    total_matches: int = Field(default=0, ge=0)
    skipped_shown: int = Field(default=0, ge=0)
    area_id: str | None = None
    requested_limit: int = DEFAULT_LIMIT
    # Places left out because the catalog cannot show that they meet a condition.
    price_unknown: int = Field(default=0, ge=0)
    price_straddles: int = Field(default=0, ge=0)
    hours_unknown: int = Field(default=0, ge=0)
    quality_unknown: int = Field(default=0, ge=0)
    needs: Literal['area', 'anchor', 'criteria', 'interests'] | None = None
    reason: Literal['AREA_NOT_IN_CATALOG', 'ANCHOR_NOT_FOUND', 'ANCHOR_WITHOUT_COORDINATES'] | None = None
    choices: list[PlaceReference] = Field(default_factory=list, max_length=CHOICE_LIMIT)
    warnings: list[SearchWarning] = Field(default_factory=list)
    context: SearchContext | None = None
    error_code: str | None = None
    retryable: StrictBool = False
    validation_error: SearchValidationError | None = None

    @model_validator(mode='after')
    def consistent_payload(self):
        if (self.status == 'COMPLETED') != bool(self.items) or (self.status == 'NEEDS_CHOICE') != bool(self.choices):
            raise ValueError('Payload must match the status')
        if (self.status == 'NEEDS_INPUT') != (self.needs is not None):
            raise ValueError('NEEDS_INPUT must state what is missing')
        if (self.status == 'FAILED') != (self.error_code is not None):
            raise ValueError('Only a failure carries an error code')
        if self.status in {'COMPLETED', 'NO_RESULTS'} and self.context is None:
            raise ValueError('A finished search keeps its context')
        return self
