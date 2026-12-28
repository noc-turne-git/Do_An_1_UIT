"""Contracts for the read-only analysis of an accepted itinerary in chat."""
from typing import Literal

from pydantic import Field, StrictBool, StrictInt, model_validator

from shared.contracts import CostRange, Model, NonEmpty

TOOL_NAME = 'analyze_itinerary'

AnalysisFocus = Literal['overview', 'budget', 'route', 'density', 'suitability', 'explanation', 'improvement']
Topic = Literal['budget', 'route', 'density', 'planning']


class AnalyzeItineraryArgs(Model):
    focuses: list[AnalysisFocus] = Field(min_length=1, max_length=3)
    answer_focus: NonEmpty = Field(max_length=2000, description='The complete standalone question, with every '
                                   'qualifier and presentation requirement the user stated.')
    day: StrictInt | None = Field(default=None, ge=1, description='The trip day asked about, null for the whole trip.')
    reference_id: NonEmpty | None = Field(default=None, max_length=256, description='The asked place, from place_refs.')
    place_name: NonEmpty | None = Field(default=None, max_length=200,
                                        description='The asked place when it has no entry in place_refs.')

    @model_validator(mode='after')
    def one_place(self):
        if self.reference_id is not None and self.place_name is not None:
            raise ValueError('Identify the place by reference_id or place_name, not both')
        return self


class ScheduledStop(Model):
    start: str
    end: str
    kind: str
    name: str
    meal_type: str | None = None
    travel_minutes_before: int | None = None
    cost: CostRange | None = None
    price_status: str
    included_in_shared_ticket: bool = Field(default=False, exclude_if=lambda value: not value)


class DaySchedule(Model):
    day: int
    date: str | None = None
    departure_time: str | None = None
    return_time: str | None = None
    stops: list[ScheduledStop]


class CategoryCost(Model):
    category: str
    included_in_total: StrictBool
    known_cost: CostRange
    unpriced_items: int = 0
    estimated_items: int = 0
    percent_of_total: float | None = None
    percent_of_budget: float | None = None


class DayCost(Model):
    day: int
    total: CostRange | None
    excluding_lodging: CostRange | None
    unpriced_items: int = 0


class LodgingCost(Model):
    name: str
    nights: int
    total: CostRange | None
    recorded_on_day: int | None
    price_status: str


class CostFacts(Model):
    currency: str
    reconciled: StrictBool
    total: CostRange | None
    included_categories: list[str]
    excluded_categories: list[str]
    budget: int | None = None
    budget_limit: int | None = None
    remaining_budget: int | None = None
    percent_of_budget: float | None = None
    percentages_use: Literal['upper_bound'] = 'upper_bound'
    categories: list[CategoryCost]
    days: list[DayCost]
    most_expensive_days_excluding_lodging: list[int] = Field(default_factory=list)
    lodging: LodgingCost | None = None


class LegFact(Model):
    from_name: str
    to_name: str
    minutes: int
    distance_m: int | None = None


class DayRoute(Model):
    day: int
    known_travel_minutes: int
    distance_m: int | None = None
    legs_without_time: int = 0
    longest_leg: LegFact | None = None


class RouteFacts(Model):
    mode: str | None
    total_known_travel_minutes: int
    days: list[DayRoute]
    most_travel_days: list[int]


class DayDensity(Model):
    day: int
    visits: int
    meals: int
    pace: str | None = None
    target_visits: int | None = None
    preferred_max_visits: int | None = None
    versus_target: Literal['above_preferred_max', 'above_target', 'on_target', 'below_target'] | None = None
    busy_minutes: int
    preferred_busy_minutes: int | None = None
    rest_minutes: int
    free_minutes_between_stops: int
    first_stop_start: str | None = None
    last_stop_end: str | None = None


class TravelerFacts(Model):
    adults: int | None = None
    children: int | None = None
    children_ages: list[int] = Field(default_factory=list)
    interests: list[str] = Field(default_factory=list)
    stated_conditions: list[str] = Field(default_factory=list)


class PlaceSelection(Model):
    """Recorded evidence about one place. It never states why the solver picked it."""
    name: str
    role: str | None = None
    scheduled: StrictBool
    scheduled_at: list[str] = Field(default_factory=list)
    in_candidate_pool: StrictBool | None = None
    required_by_user: StrictBool | None = None
    avoided_by_user: StrictBool | None = None
    kept_from_previous_version: StrictBool | None = None
    rating: float | None = None
    rating_count: int | None = None
    matched_interests: list[str] = Field(default_factory=list)
    suitability_rank: int | None = None
    suitability_compared: int | None = None
    cost: CostRange | None = None
    price_status: str | None = None
    nightly_cost: int | None = None
    nightly_cost_rank_from_cheapest: int | None = None
    lodging_options_compared: int | None = None


class AnalysisFacts(Model):
    total_days: int
    asked_day: int | None = None
    checked_when_planned: StrictBool
    schedule: list[DaySchedule]
    cost: CostFacts | None = None
    route: RouteFacts | None = None
    density: list[DayDensity] | None = None
    travelers: TravelerFacts | None = None
    places: list[PlaceSelection] = Field(default_factory=list)


class AnalysisNote(Model):
    code: str
    topic: Topic
    message: str
    severity: Literal['info', 'warning'] = 'info'
    day: int | None = None


class AnalysisValidationError(Model):
    code: Literal['INVALID_PLACE_BINDING']
    field: str
    valid_reference_ids: list[str]


class AnalyzeItineraryResult(Model):
    status: Literal['COMPLETED', 'NEEDS_INPUT', 'NO_ITINERARY', 'FAILED']
    itinerary_id: str | None = None
    source: Literal['current', 'before_edit', 'history'] | None = None
    answer_focus: str | None = None
    facts: AnalysisFacts | None = None
    findings: list[AnalysisNote] = Field(default_factory=list)
    suggestions: list[AnalysisNote] = Field(default_factory=list)
    limitations: list[AnalysisNote] = Field(default_factory=list)
    message: str | None = None
    error_code: str | None = None
    validation_error: AnalysisValidationError | None = None

    @model_validator(mode='after')
    def consistent_payload(self):
        if (self.status == 'COMPLETED') != (self.facts is not None and self.answer_focus is not None):
            raise ValueError('Only a completed analysis carries facts')
        if (self.status == 'FAILED') != (self.error_code is not None):
            raise ValueError('Only a failure carries an error code')
        if self.status in {'NEEDS_INPUT', 'NO_ITINERARY'} and not self.message:
            raise ValueError('A stopped analysis states what is missing')
        return self
