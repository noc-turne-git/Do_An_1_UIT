"""Contracts for read-only, standalone place cost estimates in chat."""
from datetime import date
from typing import Annotated, Literal

from pydantic import Field, StrictBool, StrictInt, model_validator

from ai.schemas.place_contracts import (
    BATCH_LIMIT, CHOICE_LIMIT, CostContext, PlaceAnswerFocus, PlaceKey, PlaceReference, PlaceSelector, WebPriceEvidence,
)
from shared.contracts import FREE_MEAL_BELOW_AGE, Model

TOOL_NAME = 'estimate_place_cost'

People = Annotated[StrictInt, Field(ge=0, le=100)]
Quantity = Annotated[StrictInt, Field(ge=1, le=100)]
Amount = Annotated[StrictInt, Field(ge=0)]


class CostPlace(PlaceSelector):
    nights: Quantity | None = Field(default=None, description='Nights stayed at this lodging.')
    meals: Quantity | None = Field(default=None, description='Total meals (or drinks) per person at this venue.')


class AreaMeals(Model):
    """General food cost when no venue is named."""
    area: PlaceKey | None = None
    meals_per_day: Quantity | None = None
    days: Quantity | None = None


class EstimatePlaceCostArgs(Model):
    places: list[CostPlace] | None = Field(default=None, min_length=1, max_length=BATCH_LIMIT)
    area_meals: AreaMeals | None = None
    party_size: Quantity | None = None
    adults: People | None = None
    children: People | None = None
    children_ages: list[Annotated[StrictInt, Field(ge=0, le=17)]] | None = None
    room_count: Quantity | None = None
    visit_date: date | None = None
    answer_focus: PlaceAnswerFocus | None = Field(default=None, description='The standalone question, with any budget '
        'limit, ticket type, language or format the user stated. Used only to word prices found on the web.')

    @model_validator(mode='after')
    def consistent_request(self):
        if (self.places is None) == (self.area_meals is None):
            raise ValueError('Use exactly one of places and area_meals')
        if self.party_size is not None:
            known = (self.adults or 0) + (self.children or 0)
            both = self.adults is not None and self.children is not None
            if known > self.party_size or (both and known != self.party_size):
                raise ValueError('party_size must equal adults plus children')
        elif self.adults == 0 and not self.children:
            raise ValueError('The party needs at least one person')
        if self.children_ages and (self.children is None or len(self.children_ages) > self.children):
            raise ValueError('children_ages requires children and at most one age per child')
        return self


class CostFare(Model):
    """One audience's share of a ticket with separate fares."""
    audience: Literal['adult', 'child']
    count: Quantity
    unit_min: Amount
    unit_max: Amount


PriceGroup = Literal['verified', 'estimated', 'free', 'unknown']
MissingCost = Literal['price', 'child_price', 'child_ages', 'room_allocation', 'shared_ticket',
                      'service_details', 'invalid_price', 'not_found', 'web_price', 'web_unavailable']
FactSource = Literal['user', 'previous', 'trip', 'default']


class CostItem(Model):
    place_id: str | None = None
    name: str
    category: Literal['lodging', 'meal', 'cafe', 'snack', 'ticket', 'other'] = 'other'
    status: Literal['PRICED', 'PARTIAL', 'UNPRICED']
    price_group: PriceGroup = 'unknown'
    price_status: str = 'UNKNOWN'
    # The stored charge, before multiplying. Also shown when a total is not possible.
    unit: str | None = None
    unit_min: Amount | None = None
    unit_max: Amount | None = None
    charged_people: People | None = None
    rooms: list[Quantity] = Field(default_factory=list)
    nights: Quantity | None = None
    meals: Quantity | None = None
    audience_tariff: StrictBool = False
    fares: list[CostFare] = Field(default_factory=list)  # The unit fares behind an audience tariff.
    child_fare_estimated: StrictBool = False  # No child fare is stored, so children use the adult fare.
    total_min: Amount | None = None
    total_max: Amount | None = None
    missing: MissingCost | None = None
    shared_with: str | None = None  # The place whose line already includes this ticket.
    conditions: list[str] = Field(default_factory=list)
    source_urls: list[str] = Field(default_factory=list)
    snapshot_as_of: str | None = None
    catalog_warning: str | None = None

    @model_validator(mode='after')
    def known_amounts(self):
        if (self.total_min is None) != (self.status == 'UNPRICED') or (self.total_min is None) != (self.total_max is None):
            raise ValueError('Only a priced item carries amounts')
        if (self.status == 'PRICED') != (self.missing is None):
            raise ValueError('An incomplete item must state what is missing')
        if (self.price_group == 'unknown') != (self.status == 'UNPRICED'):
            raise ValueError('Price group must match the priced status')
        return self


class AreaMealCost(Model):
    """Median observed price range per person and meal."""
    area_id: str
    sample_count: Annotated[StrictInt, Field(ge=0)]
    minimum_samples: Annotated[StrictInt, Field(ge=1)]
    unit_min: Amount | None = None
    unit_max: Amount | None = None
    meals_per_day: Quantity
    days: Quantity


class CostParty(Model):
    adults: People
    children: People
    children_ages: list[int] = Field(default_factory=list)
    source: FactSource
    composition_assumed: StrictBool = False  # Only a total was given, so everyone uses the adult price.

    @property
    def total(self):
        return self.adults + self.children

    @property
    def meal_payers(self):
        """Guests charged for food, by the same rule as the trip planner."""
        return self.total - sum(age < FREE_MEAL_BELOW_AGE for age in self.children_ages)


class CostValidationError(Model):
    code: Literal['INVALID_PLACE_BINDING', 'DUPLICATE_PLACE']
    field: str
    request_index: int | None = None
    valid_reference_ids: list[str] = Field(default_factory=list)


class EstimatePlaceCostResult(Model):
    status: Literal['COMPLETED', 'PARTIAL', 'NEEDS_INPUT', 'NEEDS_CHOICE', 'FAILED']
    scope: Literal['places', 'area'] = 'places'
    party: CostParty | None = None
    nights_source: FactSource | None = None
    rooms_source: FactSource | None = None
    items: list[CostItem] = Field(default_factory=list, max_length=BATCH_LIMIT)
    area_meals: AreaMealCost | None = None
    total_min: Amount | None = None  # Null when any part is unknown.
    total_max: Amount | None = None
    known_min: Amount | None = None
    known_max: Amount | None = None
    needs: list[Literal['place', 'area', 'party', 'nights']] = Field(default_factory=list)
    choices: list[PlaceReference] = Field(default_factory=list, max_length=BATCH_LIMIT * CHOICE_LIMIT)
    context: CostContext | None = None
    # Places of this request that only the web has a price for.
    web_prices: list[WebPriceEvidence] = Field(default_factory=list, max_length=BATCH_LIMIT)
    answer_focus: str | None = None
    error_code: str | None = None
    retryable: StrictBool = False
    validation_error: CostValidationError | None = None
