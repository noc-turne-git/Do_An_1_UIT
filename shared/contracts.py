"""Shared data contracts; system overview: docs/architecture/Architecture.md.

Storage is documented in docs/architecture/Database.md. These models validate
shape and invariants; itinerary business checks live in ai/planning/validator.py.
"""
from collections import Counter
from copy import deepcopy
from datetime import date
from enum import StrEnum
from fractions import Fraction
from hashlib import sha256
from math import ceil, floor
from uuid import UUID
from typing import Annotated, Generic, Literal, TypeVar

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, JsonValue, StrictInt, StrictBool, field_validator, model_validator, model_serializer
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from shared.budget_scope import budget_category, canonical_budget_scope
from shared.clarification_config import DEFAULT_MAX_DESTINATION_ROUNDS
from shared.planning_endpoints import VIRTUAL_END, VIRTUAL_IDS, VIRTUAL_START, day_endpoints
from shared.transport import selected_transport
from shared.experience_types import ExperienceType
from shared.taxonomy import PLANNING_TAXONOMIES, ServiceTag, Taxonomy

Money = Annotated[StrictInt, Field(ge=0, le=9223372036854775807)]
Minutes = Annotated[StrictInt, Field(ge=0, le=2147483647)]
Confidence = Annotated[float, Field(ge=0, le=1)]
Clock = Annotated[str, Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")]
Step = Literal["request_parser", "destination_agent", "constraint_planner", "place_agent", "budget_module", "planning_input_builder", "planning_engine", "validator", "explainer"]
PriceStatus = Literal["ESTIMATED", "UNKNOWN", "VERIFIED_FREE", "ESTIMATED_FREE"]
PublishedPriceStatus = Literal["VERIFIED_PRICE", "VERIFIED_FREE", "DOCUMENTED_PRICE", "ESTIMATED", "ESTIMATED_FREE", "UNKNOWN"]
PriceLimitStatus = Literal["MET", "ABOVE_LIMIT", "UNKNOWN", "INCOMPATIBLE_UNIT", "INSUFFICIENT_EVIDENCE"]
SolverStatus = Literal["feasible", "infeasible", "partial", "error"]
MealRole = Literal["breakfast", "lunch", "dinner"]
ServiceScope = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$")]


class Unit(StrEnum):
    MEAL = "VND_PER_PERSON_MEAL"
    VISIT = "VND_PER_PERSON_VISIT"
    NIGHT = "VND_PER_PERSON_NIGHT"
    FREE = "VND_FREE"
    DRINK = "VND_PER_PERSON_DRINK"
    SNACK = "VND_PER_PERSON_SNACK"
    TOUR = "VND_PER_PERSON_TOUR"
    ROUND_TRIP = "VND_PER_PERSON_ROUND_TRIP"
    MONUMENT = "VND_PER_PERSON_MONUMENT"
    BOAT_TRIP = "VND_PER_PERSON_BOAT_TRIP"
    ROOM_NIGHT = "VND_PER_ROOM_NIGHT"
    GROUP_VISIT = "VND_PER_GROUP_VISIT"


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Contract(Model):
    schema_version: Literal["1.0", "1.1"] = "1.0"


SelectionIntent = Literal["EXPLICIT", "USER_UNKNOWN", "ANY_DESTINATION",
                          "DELEGATE_SELECTION", "UNSPECIFIED"]
SelectionAuthority = Literal["USER", "AGENT", "SYSTEM"] | None
DestinationSource = Literal["user", "AGENT_DELEGATED", "SYSTEM_DEFAULT"] | None
QuestionKind = Literal["trip_request", "destination_info", "destination_choice", "planning_interaction"]
DestinationAction = Literal['none', 'delegate', 'suggest_again', 'refine']
PositiveInt = Annotated[StrictInt, Field(gt=0)]
NonEmpty = Annotated[str, Field(min_length=1, pattern=r"\S")]
SCHEDULING_PACES = ('relaxed', 'balanced', 'active')
SCHEDULING_PACE_ALIASES = {'thư thả': 'relaxed', 'cân bằng': 'balanced', 'khám phá nhiều': 'active'}
SUPPORTED_SCHEDULING_PACES = (*SCHEDULING_PACES, *SCHEDULING_PACE_ALIASES)
CHILD_AGES_FIELD = 'travelers.children_ages'
FREE_MEAL_BELOW_AGE = 5
TRIP_NEVER_DEFAULT = frozenset({'trip.start_date', 'trip.end_date', 'trip.duration_days', 'travelers.adults',
                                'preferences.transport_modes'})
TRIP_COLLECTION_FIELDS = (
    'trip.start_date', 'trip.end_date', 'trip.duration_days', 'travelers.adults', 'travelers.children',
    'budget.amount', 'budget.scope', 'preferences.interests', 'preferences.pace',
    'preferences.transport_modes',
)
TripFieldState = Literal['UNASKED', 'DECLINED', 'SPECIFIED']
DestinationFieldDecision = Literal['UNKNOWN', 'FLEXIBLE', 'AI_DECIDE', 'NO_PREFERENCE',
                                   'DEFERRED', 'SPECIFIED']
LEGACY_DECLINED_DECISIONS = frozenset({'UNKNOWN', 'FLEXIBLE', 'AI_DECIDE',
                                      'NO_PREFERENCE', 'DEFERRED'})


class SelectionProvenance(Model):
    """Audit evidence for a user's stated intent or answer.

    This deliberately is not the source of a resolved destination.  That is
    represented by ``destination_source`` on ``SelectionPolicy``.
    """
    source: Literal["user"]
    evidence: NonEmpty
    episode_id: UUID | None = None
    question_id: UUID | None = None

    @model_validator(mode="after")
    def linked(self):
        if self.question_id is not None and self.episode_id is None:
            raise ValueError("question provenance requires episode_id")
        return self


class SelectionPolicy(Model):
    selection_intent: SelectionIntent = "UNSPECIFIED"
    selection_authority: SelectionAuthority = None
    destination_source: DestinationSource = None
    selection_provenance: SelectionProvenance | None = None

    @field_validator('destination_source', mode='before')
    @classmethod
    def normalize_user_source(cls, value):
        return 'user' if value == 'USER' else value

    @model_validator(mode="after")
    def authority_is_explicit(self):
        intent, authority, source = (self.selection_intent, self.selection_authority,
                                     self.destination_source)
        if intent == 'EXPLICIT':
            if authority != 'USER' or source != 'user':
                raise ValueError('explicit destination requires USER authority and user source')
        elif intent == 'USER_UNKNOWN':
            if authority != 'USER' or source not in {None, 'user'}:
                raise ValueError('USER_UNKNOWN retains USER authority without a system source')
        elif intent == 'ANY_DESTINATION':
            if (authority, source) not in {('USER', None), ('USER', 'user'),
                                           ('SYSTEM', 'SYSTEM_DEFAULT')}:
                raise ValueError('ANY_DESTINATION requires USER choice or SYSTEM_DEFAULT')
        elif intent == 'DELEGATE_SELECTION':
            if not ((authority == 'USER' and source is None)
                    or (authority == 'AGENT' and source in {None, 'AGENT_DELEGATED'})):
                raise ValueError('delegation starts with USER choice; an authorized grant may assign AGENT')
        elif authority is not None or source is not None:
            raise ValueError('UNSPECIFIED must not assign decision authority or source')
        return self


class Destination(SelectionPolicy):
    selection_mode: Literal["explicit", "implicit", "ambiguous"] | None
    city: str | None
    province: str | None
    country: str | None
    candidate_cities: list[str]
    preferred_areas: list[str]
    must_visit: list[str]
    avoid_places: list[str]


class TripBoundary(Model):
    datetime: AwareDatetime | None
    location: str | None


class RoomRequirement(Model):
    room_count: PositiveInt | None = None
    occupancies: tuple[PositiveInt, ...] = ()

    @model_validator(mode="after")
    def consistent_count(self):
        if not (self.room_count or self.occupancies):
            raise ValueError("Room requirement needs a count or occupancies")
        if self.room_count and self.occupancies and self.room_count != len(self.occupancies):
            raise ValueError("Room count differs from the requested occupancies")
        return self

    def fits_party(self, party_size):
        return bool(party_size and (sum(self.occupancies) == party_size if self.occupancies
                                   else self.room_count <= party_size))


class Trip(Model):
    start_date: date | None
    end_date: date | None
    timing_note: NonEmpty | None = None
    duration_days: Annotated[StrictInt, Field(ge=1)] | None
    timezone: str | None
    arrival: TripBoundary
    departure: TripBoundary
    lodging_required: StrictBool | None = None
    lodging_nights: Minutes | None = None
    lodging_preferences: str | None = None
    room_requirement: RoomRequirement | None = None

    @model_serializer(mode="wrap")
    def compatible_payload(self, handler):
        payload = handler(self)
        for key in ("timing_note", "lodging_required", "lodging_nights", "lodging_preferences", "room_requirement"):
            if payload.get(key) is None:
                payload.pop(key, None)
        return payload

    @field_validator("timezone")
    @classmethod
    def valid_timezone(cls, value):
        if value is not None:
            try:
                ZoneInfo(value)
            except (ZoneInfoNotFoundError, ValueError) as exc:
                raise ValueError("Unknown IANA timezone") from exc
        return value

    @model_validator(mode="after")
    def dates_in_order(self):
        if self.lodging_nights and (self.lodging_required is False or
                self.duration_days is not None and self.lodging_nights >= self.duration_days):
            raise ValueError("Lodging nights conflict with lodging intent or trip length")
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValueError("end_date must be >= start_date")
        if self.start_date and self.end_date and self.duration_days is not None:
            if self.duration_days != (self.end_date - self.start_date).days + 1:
                raise ValueError("duration_days must match inclusive date range")
        if self.arrival.datetime and self.departure.datetime and self.arrival.datetime > self.departure.datetime:
            raise ValueError("departure must not precede arrival")
        return self


class Travelers(Model):
    adults: Annotated[StrictInt, Field(ge=0)] | None
    children: Annotated[StrictInt, Field(ge=0)] | None
    children_ages: list[Annotated[StrictInt, Field(ge=0, le=17)]]
    # Same order as children_ages. Some venues sell child tickets by height.
    children_heights_cm: list[Annotated[StrictInt, Field(ge=30, le=220)]] = Field(
        default_factory=list, exclude_if=lambda value: not value)

    @model_validator(mode="after")
    def ages_fit_party(self):
        if self.children is not None and len(self.children_heights_cm) > self.children:
            raise ValueError("Child heights exceed the confirmed number of children")
        if self.children is not None and len(self.children_ages) > self.children:
            raise ValueError("Child ages exceed the confirmed number of children")
        return self

    @property
    def missing_child_ages(self) -> bool:
        return len(self.children_ages) < (self.children or 0)

    @property
    def meal_payers(self) -> int | None:
        """Guests charged for food. A child whose age is unknown is charged as an adult."""
        if self.adults is None or self.children is None:
            return None
        return self.adults + self.children - sum(age < FREE_MEAL_BELOW_AGE for age in self.children_ages)


class Budget(Model):
    amount: Money | None
    currency: str
    scope: str | None
    includes: list[str]
    excludes: list[str]
    flexibility: str
    max_overrun_percent: Annotated[float, Field(ge=0)]
    preferences: dict[str, str] | None = None

    @field_validator("includes", "excludes")
    @classmethod
    def canonical_categories(cls, values):
        return list(dict.fromkeys(budget_category(value) or value for value in values))

    @field_validator("scope", mode="before")
    @classmethod
    def canonical_scope(cls, value):
        return canonical_budget_scope(value) or value if isinstance(value, str) else value

    @model_validator(mode="after")
    def strict_budget(self):
        if self.flexibility in ("strict", "fixed", "hard", "cứng") and self.max_overrun_percent != 0:
            raise ValueError("strict budget requires max_overrun_percent = 0")
        return self


class PlanningBudget(Budget):
    """The limit used for one solve, in VND for the whole group and trip."""
    currency: Literal["VND"]
    scope: Literal["whole_trip"] | None
    flexibility: Literal["strict", "fixed", "hard", "cứng", "flexible", "unspecified"]

    @model_validator(mode="before")
    @classmethod
    def from_budget(cls, value):
        return value.model_dump() if isinstance(value, Budget) and not isinstance(value, cls) else value

    @model_validator(mode="after")
    def valid_for_execution(self):
        if (self.currency != "VND" or self.scope not in ("whole_trip", None)
                or self.amount is not None and self.scope is None
                or self.flexibility not in ("strict", "fixed", "hard", "cứng", "flexible", "unspecified")):
            raise ValueError("Planning budget must be expressed in VND for the whole group and trip")
        return self

class TaxonomyInterest(Model):
    text: NonEmpty
    taxonomy_ids: list[Taxonomy] = Field(default_factory=list)
    service_tags: list[ServiceTag] = Field(default_factory=list, exclude_if=lambda v: not v)
    query: Annotated[NonEmpty, Field(max_length=400)] | None = Field(default=None, exclude_if=lambda v: v is None)
    origin: Literal["explicit", "inferred"] | None = Field(default=None, exclude_if=lambda v: v is None)
    is_hard: StrictBool = False

    @model_validator(mode="after")
    def valid_intent(self):
        if self.is_hard and self.origin == "inferred":
            raise ValueError("An inferred interest cannot be mandatory")
        if self.is_hard and self.taxonomy_ids and self.service_tags:
            raise ValueError("Use separate mandatory interests for taxonomy and service requirements")
        return self


class Preferences(Model):
    interests: list[str] | None
    pace: str | None = Field(description="Scheduling pace: relaxed, balanced, or active; legacy approved labels thư thả, cân bằng, khám phá nhiều are also supported. Preserve original stored values; unsupported values require clarification.")
    transport_modes: list[str] | None
    taxonomy_interests: list[TaxonomyInterest] = Field(default_factory=list, exclude_if=lambda value: not value)

    @model_validator(mode="after")
    def active_taxonomy_interests(self):
        active = set(self.interests or ())
        if len({item.text for item in self.taxonomy_interests}) != len(self.taxonomy_interests):
            raise ValueError("Supply one taxonomy_interests entry per distinct interest")
        self.taxonomy_interests = [interest for interest in self.taxonomy_interests if interest.text in active]
        return self

    @property
    def has_unmapped_required_interest(self):
        return any(i.is_hard and not (i.taxonomy_ids or i.service_tags) for i in self.taxonomy_interests)

class DailyPreference(Model):
    day: Annotated[StrictInt, Field(ge=1)]
    activity_start: Clock | None
    activity_end: Clock | None
    return_by: Clock | None
    start_location: str | None
    end_location: str | None
    min_activities: Minutes | None
    target_activities: Minutes | None
    max_activities: Minutes | None
    rest_minutes: Minutes | None
    pace_override: str | None = Field(description="Optional daily pace: relaxed, balanced, or active; legacy approved labels thư thả, cân bằng, khám phá nhiều are also supported.")


CONSTRAINT_SCOPES = {
    "avoid_region": ("destination",), "require_region": ("destination",),
    "avoid_place_type": ("place",), "lodging_requirement": ("lodging",),
    "place_feature": ("activity", "meal", "lodging", "service", "place"),
}


class AdditionalConstraint(Model):
    description: str
    type: str
    is_hard: StrictBool
    scope: Literal["destination", "activity", "meal", "lodging", "service", "place"] | None = Field(
        default=None, exclude_if=lambda v: v is None)
    taxonomy_ids: list[Taxonomy] = Field(default_factory=list, exclude_if=lambda v: not v)
    service_tags: list[ServiceTag] = Field(default_factory=list, exclude_if=lambda v: not v)
    quantifier: Literal["all", "at_least"] = Field(default="all", exclude_if=lambda v: v == "all")
    min_count: PositiveInt | None = Field(default=None, exclude_if=lambda v: v is None)

    @model_validator(mode="after")
    def valid_scope(self):
        if self.scope is None:
            if (self.type == "place_feature" or self.taxonomy_ids or self.service_tags
                    or self.quantifier != "all" or self.min_count is not None):
                raise ValueError("Structured constraints require scope")
            return self  # Existing checkpoints predate scoped conditions.
        if self.scope not in CONSTRAINT_SCOPES.get(self.type, ()) or not self.description.strip():
            raise ValueError("Unsupported type/scope pair. Use typed fields for prices, meals and time")
        if bool(self.service_tags) != (self.scope == "service"):
            raise ValueError("Only service scope requires service_tags")
        if bool(self.taxonomy_ids) != (self.type == "avoid_place_type"):
            raise ValueError("Only avoid_place_type requires taxonomy_ids")
        if (self.quantifier == "at_least") != (self.min_count is not None):
            raise ValueError("min_count is required only for at_least")
        if self.min_count and (self.type != "place_feature" or self.scope in {"place", "lodging"} or not self.is_hard):
            raise ValueError("at_least requires a mandatory activity, meal or service feature")
        return self

    @property
    def constraint_id(self):
        return sha256(self.model_dump_json().encode()).hexdigest()


class RequirementProvenance(Model):
    source: Literal["user", "inferred"]
    evidence: NonEmpty


class PriceLimit(Model):
    id: Annotated[str, Field(min_length=1)]
    taxonomy: Taxonomy | None = None
    place_reference: str | None = None
    service_scope: ServiceScope
    amount: Money
    currency: Literal["VND"]
    unit: Unit
    comparison: Literal["lte", "lt"] = "lte"
    quantifier: Literal["at_least", "all"]
    minimum_count: Annotated[StrictInt, Field(ge=1)] = 1
    is_hard: StrictBool
    provenance: RequirementProvenance

    @model_validator(mode="after")
    def identifiable_target(self):
        if self.taxonomy is None and not self.place_reference:
            raise ValueError("Price limit requires a taxonomy or place reference")
        return self


class MealRequirement(Model):
    role: MealRole | Literal["any"]
    place_reference: str | None = None
    taxonomy: Taxonomy | None = None
    first_day: Annotated[StrictInt, Field(ge=1)] | None = None
    last_day: Annotated[StrictInt, Field(ge=1)] | None = None
    minimum_count: Annotated[StrictInt, Field(ge=1)] = 1
    is_hard: StrictBool
    provenance: RequirementProvenance
    earliest_start: Clock | None = Field(default=None, exclude_if=lambda v: v is None)
    latest_end: Clock | None = Field(default=None, exclude_if=lambda v: v is None)

    @model_validator(mode="after")
    def ordered_days(self):
        if self.last_day is not None and (self.first_day is None or self.last_day < self.first_day):
            raise ValueError("Meal day range requires an ordered first and last day")
        if self.latest_end is not None and self.earliest_start is None:
            raise ValueError("Meal end requires a start")
        if self.earliest_start is not None and self.latest_end is not None and self.earliest_start >= self.latest_end:
            raise ValueError("Meal time window must be ordered")
        if self.earliest_start is not None and self.role == 'any':
            raise ValueError('A meal clock window requires a specific meal role')
        return self

    def applies_on(self, day: int) -> bool:
        return self.first_day is None or self.first_day <= day <= (self.last_day or self.first_day)

    @property
    def requirement_id(self) -> str:
        intent = self.model_dump_json(exclude={"place_id", "provenance"})
        return "meal:" + sha256(intent.encode()).hexdigest()


TimeSlot = Literal["morning", "afternoon", "evening"]


class VisitRequirement(Model):
    """When a venue, or a kind of venue, is visited and for how long."""
    place_reference: NonEmpty | None = None
    taxonomy: Taxonomy | None = None
    service_tag: ServiceTag | None = None
    day: PositiveInt | None = None
    time_slot: TimeSlot | None = None
    earliest_start: Clock | None = None
    latest_start: Clock | None = None
    latest_end: Clock | None = None
    duration_minutes: Annotated[StrictInt, Field(ge=5, le=1080)] | None = None
    minimum_count: Annotated[StrictInt, Field(ge=1, le=14)] = 1
    is_hard: StrictBool
    provenance: RequirementProvenance

    @model_validator(mode="after")
    def consistent_target(self):
        targets = (self.place_reference, self.taxonomy, self.service_tag)
        if sum(value is not None for value in targets) != 1:
            raise ValueError("A visit requirement needs exactly one of place_reference, taxonomy and service_tag")
        if self.taxonomy == Taxonomy.hotel:
            raise ValueError("Lodging uses the trip lodging fields, not visit requirements")
        if self.place_reference is None and self.duration_minutes is not None:
            raise ValueError("A visit duration requires a place_reference")
        if self.place_reference is not None and self.minimum_count != 1:
            raise ValueError("Repeated visits to one place use revisits")
        start, end = self.earliest_start, self.latest_end
        if start and self.latest_start and self.latest_start < start:
            raise ValueError("latest_start must not precede earliest_start")
        if end and any(value and value >= end for value in (start, self.latest_start)):
            raise ValueError("latest_end must follow the requested start")
        return self

    @property
    def requirement_id(self) -> str:
        intent = self.model_dump_json(exclude={"place_id", "provenance"})
        return "visit:" + sha256(intent.encode()).hexdigest()


class PlaceVisitRequirement(VisitRequirement):
    place_id: str | None = None


class PlacePriceLimit(PriceLimit):
    place_id: str | None = None


class PlaceMealRequirement(MealRequirement):
    place_id: str | None = None


class RequestMeta(Model):
    raw_prompt: str
    field_sources: dict[str, Literal["user", "default", "inferred"]]
    field_confidences: dict[str, Confidence]
    field_decisions: dict[str, TripFieldState | DestinationFieldDecision] = Field(
        default_factory=dict, json_schema_extra={
            'properties': {path: {'enum': ['UNASKED', 'DECLINED', 'SPECIFIED']}
                           for path in TRIP_COLLECTION_FIELDS},
            'patternProperties': {r'^destination\.': {'enum': [
                'UNKNOWN', 'FLEXIBLE', 'AI_DECIDE', 'NO_PREFERENCE', 'DEFERRED', 'SPECIFIED']}},
        })
    parser_status: Literal["clarifying", "ready", "error"] | None = None

    @field_validator('field_decisions', mode='before')
    @classmethod
    def normalize_decisions(cls, value):
        if not isinstance(value, dict):
            return value
        decisions = dict(value)
        for path, decision in decisions.items():
            collected = path in TRIP_COLLECTION_FIELDS or path == CHILD_AGES_FIELD
            if collected and decision in LEGACY_DECLINED_DECISIONS:
                decisions[path] = 'DECLINED'
            elif not collected and decision in {'UNASKED', 'DECLINED'}:
                raise ValueError(f'Trip collection state is not applicable to {path}')
        return decisions

    @model_serializer(mode='wrap')
    def compatible_payload(self, handler):
        payload = handler(self)
        # Preserve historical workflow artifacts byte-for-byte when chat metadata is absent.
        if not self.field_decisions:
            payload.pop('field_decisions', None)
        if self.parser_status is None:
            payload.pop('parser_status', None)
        return payload

    @model_validator(mode="after")
    def inferred_confidences(self):
        for path, source in self.field_sources.items():
            if source == "inferred" and path not in self.field_confidences:
                raise ValueError(f"inferred field requires confidence: {path}")
        return self


class OmittedMeal(Model):
    role: MealRole
    day: PositiveInt | None = None


class PlaceRevisit(Model):
    place_reference: NonEmpty
    occurrences: Annotated[StrictInt, Field(ge=2, le=14)] = 2


class TripRequest(Contract):
    destination: Destination
    trip: Trip
    travelers: Travelers
    budget: Budget
    preferences: Preferences
    daily_preferences: list[DailyPreference]
    must_do: list[str]
    additional_constraints: list[AdditionalConstraint]
    price_limits: list[PriceLimit] = Field(default_factory=list, exclude_if=lambda value: not value)
    meal_requirements: list[MealRequirement] = Field(default_factory=list, exclude_if=lambda value: not value)
    omitted_meals: list[OmittedMeal] = Field(default_factory=list, exclude_if=lambda value: not value)
    allow_restaurant_repeats: StrictBool = Field(
        default=False, exclude_if=lambda value: not value,
        description="True only if the user accepts eating at one restaurant on several days.")
    revisits: list[PlaceRevisit] = Field(default_factory=list, exclude_if=lambda value: not value)
    visit_requirements: list[VisitRequirement] = Field(default_factory=list, exclude_if=lambda value: not value)
    meta: RequestMeta
    missing_fields: list[str]

    @model_validator(mode="after")
    def unique_price_limits(self):
        if len({limit.id for limit in self.price_limits}) != len(self.price_limits):
            raise ValueError("Price limits require unique IDs")
        durations = {}
        for item in self.visit_requirements:
            if item.duration_minutes is not None and durations.setdefault(
                    item.place_reference, item.duration_minutes) != item.duration_minutes:
                raise ValueError(f"visit_requirements give two durations for {item.place_reference}")
        return self

    @model_validator(mode='before')
    @classmethod
    def clear_declined_values(cls, value):
        if not isinstance(value, dict) or 'meta' not in value:
            return value
        data = deepcopy(value)
        meta = RequestMeta.model_validate(data['meta'])
        data['meta'] = meta
        # Older stored requests may still contain the retired aggregate count.
        # Leave the actual composition and the original stored artifact intact.
        travelers = data.get('travelers')
        if isinstance(travelers, dict):
            travelers.pop('total', None)
        for metadata in (meta.field_sources, meta.field_decisions, meta.field_confidences):
            metadata.pop('travelers.total', None)
        for path in TRIP_COLLECTION_FIELDS:
            if (meta.field_decisions.get(path) == 'DECLINED'
                    and meta.field_sources.get(path) != 'default'):
                group, name = path.split('.')
                if group in data:
                    if isinstance(data[group], BaseModel):
                        data[group] = data[group].model_dump()
                    data[group][name] = None
                meta.field_confidences.pop(path, None)
        return data

    @property
    def calendar_deferred(self) -> bool:
        return (self.trip.start_date is None and self.trip.end_date is None and (
            self.trip.timing_note is not None or any(
                self.meta.field_decisions.get(path) == 'DECLINED'
                for path in ('trip.start_date', 'trip.end_date'))))

    def should_ask(self, path: str) -> bool:
        """Collection eligibility; executable planning data is checked separately."""
        if path in {'trip.start_date', 'trip.end_date'} and self.calendar_deferred:
            return False
        if (path == "travelers.children" and self.travelers.children == 0
                and self.meta.field_sources.get(path) == 'default'):
            return False
        if path == CHILD_AGES_FIELD:
            # A partial list stays open; an explicit "unknown" closes the question.
            return (self.travelers.missing_child_ages
                    and self.meta.field_decisions.get(path) in {None, 'UNASKED', 'SPECIFIED'})
        if path == "preferences.interests" and self.preferences.has_unmapped_required_interest:
            return True
        if (path == 'preferences.pace' and self.preferences.pace is not None
                and self.preferences.pace not in SUPPORTED_SCHEDULING_PACES):
            return True
        if path == "preferences.transport_modes" and self.preferences.transport_modes is not None:
            return (selected_transport(self.preferences.transport_modes) is None
                    or self.meta.field_decisions[path] == "UNASKED")
        if path in TRIP_COLLECTION_FIELDS:
            return self.meta.field_decisions[path] == 'UNASKED'
        if path.startswith('destination.'):
            destination = self.destination
            answered = (destination.selection_intent != 'UNSPECIFIED'
                or destination.selection_provenance is not None
                or any(key in self.meta.field_decisions for key in (
                    'destination.city', 'destination.selection_mode', 'destination.selection_intent'))
                or (destination.city is not None and bool(destination.city.strip())
                    and self.meta.field_sources.get('destination.city') != 'default')
                or self.meta.field_sources.get('destination.selection_mode') == 'user')
            return not answered
        return self.meta.field_decisions.get(path) in {None, 'UNKNOWN'}

    def preserve_answers(self, previous: 'TripRequest') -> 'TripRequest':
        """A partial parser/API payload cannot reset already collected decisions."""
        data = self.model_dump(mode='json')
        old = previous.model_dump(mode='json')
        restored = False
        for path in TRIP_COLLECTION_FIELDS:
            if (self.should_ask(path) and not previous.should_ask(path)
                    and not (path == "preferences.interests" and self.preferences.has_unmapped_required_interest)
                    and not (path == "preferences.transport_modes" and self.preferences.transport_modes is not None)):
                group, name = path.split('.')
                data[group][name] = old[group][name]
                if path == "preferences.interests":
                    data[group]["taxonomy_interests"] = old[group].get("taxonomy_interests", [])
                for key in ('field_decisions', 'field_sources', 'field_confidences'):
                    data['meta'][key].pop(path, None)
                    if path in old['meta'].get(key, {}):
                        data['meta'][key][path] = old['meta'][key][path]
                restored = True
        if self.should_ask('destination.selection_mode') and not previous.should_ask('destination.selection_mode'):
            data['destination'] = old['destination']
            for key in ('field_decisions', 'field_sources', 'field_confidences'):
                data['meta'][key] = {path: decision for path, decision in data['meta'][key].items()
                                     if not path.startswith('destination.')}
                data['meta'][key].update({path: decision for path, decision in old['meta'].get(key, {}).items()
                                          if path.startswith('destination.')})
            restored = True
        if (CHILD_AGES_FIELD not in self.meta.field_decisions and not self.travelers.children_ages
                and data['travelers']['children'] and data['travelers']['children'] == old['travelers']['children']
                and (old['travelers']['children_ages'] or CHILD_AGES_FIELD in old['meta'].get('field_decisions', {}))):
            data['travelers']['children_ages'] = old['travelers']['children_ages']
            for key in ('field_decisions', 'field_sources', 'field_confidences'):
                if CHILD_AGES_FIELD in old['meta'].get(key, {}):
                    data['meta'][key][CHILD_AGES_FIELD] = old['meta'][key][CHILD_AGES_FIELD]
            restored = True
        if restored:
            start, end = data['trip']['start_date'], data['trip']['end_date']
            duration_changed = (data['trip']['duration_days'] != old['trip']['duration_days']
                                and data['meta']['field_sources'].get('trip.duration_days') == 'user')
            if start is not None and end is not None and not duration_changed:
                data['trip']['duration_days'] = (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
            return type(self).model_validate(data)
        return self

    @model_validator(mode="after")
    def daily_days(self):
        # Approved omission default, never replace an explicit answer or refusal.
        if (self.travelers.adults is not None and self.travelers.children is None
                and not self.travelers.children_ages
                and self.meta.field_decisions.get('travelers.children', 'UNASKED') == 'UNASKED'
                and self.meta.field_sources.get('travelers.children') not in {'user', 'inferred'}):
            self.travelers.children = 0
            self.meta.field_sources['travelers.children'] = 'default'
        days = [p.day for p in self.daily_preferences]
        if len(days) != len(set(days)):
            raise ValueError("daily_preferences days must be unique")
        duration = self.trip.duration_days
        if self.trip.start_date and self.trip.end_date:
            duration = (self.trip.end_date - self.trip.start_date).days + 1
        if duration is not None and any(day > duration for day in days):
            raise ValueError("daily_preferences day outside trip")
        if duration is not None and any(item.day and item.day > duration for item in self.visit_requirements):
            raise ValueError("visit_requirements day outside trip")
        # Migrate legacy records from confirmed user values only. Technical
        # defaults and guesses do not constitute a user answer.
        for path in TRIP_COLLECTION_FIELDS:
            group, name = path.split('.')
            value = getattr(getattr(self, group), name)
            valid = value is not None and not (isinstance(value, str) and not value.strip())
            source = self.meta.field_sources.get(path)
            decision = self.meta.field_decisions.get(path)
            if decision is None:
                decision = 'SPECIFIED' if valid and source == 'user' else 'UNASKED'
            elif decision == 'SPECIFIED' and (not valid or source == 'default'):
                decision = 'UNASKED'
            self.meta.field_decisions[path] = decision
        # Derived data, never trust a stale parser-provided list.
        self.missing_fields = [
            path for path in TRIP_COLLECTION_FIELDS
            if ((self.meta.field_decisions[path] == "UNASKED"
                 and not (path == "travelers.children" and self.travelers.children == 0
                          and self.meta.field_sources.get(path) == "default"))
                or (path == "preferences.interests" and self.preferences.has_unmapped_required_interest)
                or (path == "preferences.pace" and self.should_ask(path)))
            and not (path in {"trip.start_date", "trip.end_date"} and (duration is not None or self.calendar_deferred))
            and not (path == "trip.duration_days" and duration is not None)
        ]
        if self.should_ask('destination.selection_mode'):
            self.missing_fields.insert(0, 'destination.selection_mode')
        if self.meta.parser_status != 'error':
            self.meta.parser_status = 'clarifying' if self.missing_fields else 'ready'
        return self


class Region(Model):
    city: str
    province: str | None = None
    country: str | None = None


class CandidateRegion(Region):
    reason: str
    candidate_id: NonEmpty | None = None
    rank: PositiveInt | None = None


class DestinationConversation(Model):
    """CODE-owned conversation state, persisted with the graph snapshot."""
    phase: Literal['consulting', 'awaiting_choice', 'resolved'] = 'consulting'
    candidates: list[CandidateRegion] = Field(default_factory=list)
    candidate_batches: list[list[CandidateRegion]] = Field(default_factory=list)
    rejected_candidates: list[CandidateRegion] = Field(default_factory=list)
    delegated_candidate_ids: list[NonEmpty] = Field(default_factory=list)
    last_feedback: str | None = None
    decision_source: Literal['user', 'AGENT_DELEGATED', 'SYSTEM_DEFAULT'] | None = None

    @field_validator('decision_source', mode='before')
    @classmethod
    def normalize_user_source(cls, value):
        return 'user' if value == 'USER' else value

    @model_validator(mode='after')
    def grant_matches_offer(self):
        ids = {candidate.candidate_id for candidate in self.candidates}
        if not set(self.delegated_candidate_ids) <= ids:
            raise ValueError('Delegation must refer to candidates already offered')
        if self.phase == 'awaiting_choice' and not self.candidates:
            raise ValueError('An offer requires candidates')
        if (self.phase == 'resolved') != (self.decision_source is not None):
            raise ValueError('Only a resolved conversation has a decision source')
        if self.phase == 'resolved' and self.delegated_candidate_ids:
            raise ValueError('A completed decision consumes its delegation')
        return self


class ConstraintProposal(Model):
    proposal_id: NonEmpty
    fields: Annotated[list[NonEmpty], Field(min_length=1)]
    current_values: dict[str, object] | None = None
    proposed_values: dict[str, object]
    reason: NonEmpty

    @model_validator(mode="after")
    def proposal_fields(self):
        if set(self.fields) != set(self.proposed_values) or len(self.fields) != len(set(self.fields)):
            raise ValueError("proposal values must match unique fields")
        if self.current_values is not None and set(self.fields) != set(self.current_values):
            raise ValueError('current constraint values must match proposal fields')
        if any(path in {'meta', 'destination', 'schema_version', 'missing_fields'}
               or path.startswith(('meta.', 'destination.selection_', 'destination.destination_source'))
               for path in self.fields):
            raise ValueError('Constraint proposals cannot change selection policy or metadata')
        return self


class InformationRequest(Model):
    purpose: Literal["trip_request", "destination_info"]
    fields: Annotated[list[NonEmpty], Field(min_length=1)]
    reason: NonEmpty
    question: NonEmpty | None = None


class DestinationRecovery(Model):
    reason: NonEmpty
    fields: Annotated[list[NonEmpty], Field(min_length=1)]
    constraint_proposal: ConstraintProposal | None = None
    question: NonEmpty | None = None


class DestinationResult(Contract):
    request_type: Literal["EXPLICIT", "IMPLICIT", "AMBIGUOUS", "INSUFFICIENT"]
    selected_region: Region | None
    selection_status: Literal["selected", "needs_user_choice", "no_valid_candidate", "needs_more_info"]
    selection_reason: str
    candidate_regions: list[CandidateRegion]
    missing_fields: list[str]
    information_requests: list[InformationRequest] = Field(default_factory=list)
    recovery: DestinationRecovery | None = None
    selected_candidate_id: NonEmpty | None = None
    destination_source: DestinationSource = None
    selection_method: Literal['USER_EXPLICIT', 'USER_CHOICE', 'AGENT_DELEGATED', 'SYSTEM_DEFAULT'] | None = None
    choice_question: NonEmpty | None = None

    @field_validator('destination_source', mode='before')
    @classmethod
    def normalize_user_source(cls, value):
        return 'user' if value == 'USER' else value

    @model_validator(mode="after")
    def selection_consistent(self):
        if (self.selection_status == "selected") != (self.selected_region is not None):
            raise ValueError("selected status requires selected_region; other statuses must leave it null")
        if self.selection_status == "needs_user_choice" and not self.candidate_regions:
            raise ValueError("needs_user_choice requires at least one candidate for confirmation")
        if self.selection_status == "no_valid_candidate" and self.candidate_regions:
            raise ValueError("no_valid_candidate cannot contain candidates")
        for key in ("candidate_id", "rank"):
            values = [getattr(c, key) for c in self.candidate_regions if getattr(c, key) is not None]
            if len(values) != len(set(values)):
                raise ValueError(f"duplicate candidate {key}")
        if self.information_requests and self.selection_status != "needs_more_info":
            raise ValueError("information_requests require needs_more_info")
        if self.recovery is not None and self.selection_status != "no_valid_candidate":
            raise ValueError("recovery requires no_valid_candidate")
        return self

    def require_canonical_recovery(self):
        """Legacy results remain readable, but cannot drive routing without purpose."""
        if self.selection_status == "needs_more_info" and not self.information_requests:
            raise ValueError("needs_more_info requires structured information_requests")
        # No recovery is a valid terminal result; it must never invent a question.
        return self


T = TypeVar("T")


class Constraint(Model, Generic[T]):
    value: T
    is_hard: StrictBool


class ActivityWindow(Model):
    start: Constraint[Clock]
    end: Constraint[Clock]

    @model_validator(mode="after")
    def ordered(self):
        if self.start.value > self.end.value:
            raise ValueError("activity window start must be <= end")
        return self


class ActivityCount(Model):
    min: Constraint[Minutes]
    target: Constraint[Minutes]
    max: Constraint[Minutes]

    @model_validator(mode="after")
    def soft_target(self):
        if self.target.is_hard:
            raise ValueError("target is always soft")
        if not self.min.value <= self.target.value <= self.max.value:
            raise ValueError("activity count must satisfy min <= target <= max")
        return self


class ClockWindow(Model):
    start: Clock
    end: Clock

    @model_validator(mode="after")
    def ordered(self):
        if self.start > self.end:
            raise ValueError("Clock window must be ordered within the local day")
        return self


class MealWindow(Model):
    type: MealRole
    start: Clock
    end: Clock
    duration_minutes: Minutes
    required: StrictBool
    preferred_start: Clock | None = Field(default=None, exclude_if=lambda v: v is None)
    preferred_end: Clock | None = Field(default=None, exclude_if=lambda v: v is None)

    @model_validator(mode="after")
    def ordered(self):
        if self.start > self.end or self.duration_minutes > clock_minutes(self.end) - clock_minutes(self.start):
            raise ValueError("meal duration must fit ordered meal window")
        if (self.preferred_start is None) != (self.preferred_end is None):
            raise ValueError("Preferred meal window requires both boundaries")
        if self.preferred_start is not None and not self.start <= self.preferred_start <= self.preferred_end <= self.end:
            raise ValueError("Preferred meal times must fit the meal window")
        return self


class InterestConstraint(Constraint[str]):
    taxonomy_ids: list[Taxonomy] = Field(default_factory=list, exclude_if=lambda value: not value)
    service_tags: list[ServiceTag] = Field(default_factory=list, exclude_if=lambda v: not v)


class TimeDay(Model):
    day: Annotated[StrictInt, Field(ge=1)]
    date: date | None
    activity_window: ActivityWindow
    target_activity_count: ActivityCount
    pace: Constraint[str]
    transport_mode: Constraint[list[str]]
    meal_windows: list[MealWindow]
    rest_minutes: Constraint[Minutes]
    preferences: list[InterestConstraint]
    start_location_id: str | None = Field(default=None, description="Explicit start; null delegates to the planning endpoint policy.")
    end_location_id: str | None = Field(default=None, description="Explicit end; null delegates to the planning endpoint policy.")
    availability: ClockWindow | None = Field(default=None, exclude_if=lambda v: v is None,
        description="Hard operational bounds, distinct from the preferred activity_window.")
    visit_target: Minutes | None = Field(default=None, exclude_if=lambda v: v is None)
    preferred_visit_max: Minutes | None = Field(default=None, exclude_if=lambda v: v is None)
    preferred_busy_minutes: Minutes | None = Field(default=None, exclude_if=lambda v: v is None)


class TimeConstraints(Contract):
    authoritative_meal_windows: StrictBool = Field(default=False, exclude_if=lambda value: not value)
    days: list[TimeDay]
    required_interests: list[InterestConstraint] = Field(default_factory=list, exclude_if=lambda value: not value)
    meal_requirements: list[MealRequirement] = Field(default_factory=list, exclude_if=lambda value: not value)

    @model_validator(mode="after")
    def consecutive(self):
        from datetime import timedelta
        if any(not interest.is_hard for interest in self.required_interests):
            raise ValueError("Trip-wide required interests must be hard")
        if not self.days:
            raise ValueError("at least one day required")
        for index, day in enumerate(self.days):
            first = self.days[0].date
            expected = first + timedelta(days=index) if first is not None else None
            if day.day != index + 1 or day.date != expected:
                raise ValueError("days and dates must be consecutive starting at day 1")
        return self


class RoadAccess(Model):
    latitude: Annotated[float, Field(strict=True, ge=-90, le=90)]
    longitude: Annotated[float, Field(strict=True, ge=-180, le=180)]
    label: NonEmpty
    # The visit duration already covers the cable car both ways from this point.
    visit_includes_cable_car: StrictBool = Field(default=False, exclude_if=lambda value: not value)


class Location(Model):
    road_access: RoadAccess | None = Field(default=None, exclude_if=lambda value: value is None)
    latitude: Annotated[float, Field(ge=-90, le=90)]
    longitude: Annotated[float, Field(ge=-180, le=180)]
    address: str | None

    @field_validator("latitude", "longitude", mode="before")
    @classmethod
    def reject_boolean_coordinates(cls, value):
        if isinstance(value, bool):
            raise ValueError("Coordinates cannot be booleans")
        return value


class WeeklyHours(Model):
    weekday: Annotated[StrictInt, Field(ge=1, le=7)]
    open: Clock | None
    close: Clock | None
    is_closed: StrictBool


class SpecialHours(Model):
    date: date
    open: Clock | None
    close: Clock | None
    is_closed: StrictBool
    note: str | None = None


class OpeningHours(Model):
    timezone: str
    weekly_schedule: list[WeeklyHours]
    special_hours: list[SpecialHours]

    _valid_timezone = field_validator("timezone")(Trip.valid_timezone.__func__)


class Photo(Model):
    photo_reference: str
    url: str | None
    width: Minutes
    height: Minutes
    attributions: list[str]


class VisitDuration(Model):
    min_minutes: Minutes
    typical_minutes: Minutes
    max_minutes: Minutes
    source: str
    source_url: str | None = None
    crawled_at: date | None = None
    confidence: Confidence | None = None
    reason: str | None = None
    includes_cable_car: StrictBool = Field(default=False, exclude_if=lambda value: not value)

    @model_validator(mode="after")
    def ordered(self):
        if not self.min_minutes <= self.typical_minutes <= self.max_minutes:
            raise ValueError("visit duration must satisfy min <= typical <= max")
        if self.source == "estimated" and self.confidence is None:
            raise ValueError("estimated duration requires confidence")
        return self


class Suitability(Model):
    score_places: Annotated[StrictInt, Field(ge=0, le=100)]
    matched_interests: list[str]
    reason: str


class PlaceConstraints(Model):
    reservation_required: StrictBool | None
    accessibility_notes: list[str]


class DataQuality(Model):
    source: str
    opening_hours_verified: StrictBool
    last_verified_at: AwareDatetime | None


class PlaceSource(Model):
    type: Literal["user_requested", "agent_suggested"]
    original_name: str | None = None


class PlaceScore(Model):
    quality: Confidence
    popularity: Confidence
    relevance: Confidence
    availability: Confidence
    base_score: float
    bonus: float
    place_score: float


class FeatureCheck(Model):
    constraint_id: NonEmpty
    place_id: NonEmpty
    status: Literal["supported", "violated", "unknown"]
    evidence_ids: list[NonEmpty]


class PlaceRecommendation(Model):
    feature_checks: list[FeatureCheck] = Field(default_factory=list, exclude_if=lambda v: not v)
    score: PlaceScore
    indoor_outdoor: Literal["indoor", "outdoor", "mixed", "unknown"]
    suitable_time_slots: list[Literal["morning", "afternoon", "evening"]]
    group_suitability: list[Literal["solo", "couple", "family", "friends", "group"]]
    confidence: Confidence
    price_level: str | None = None
    warnings: list[str] = Field(default_factory=list)


class HotelStayEvidence(Model):
    check_in: Clock
    check_out: Clock
    check_in_policy: str
    schedule_basis: str
    check_in_source_url: str | None = None
    breakfast_included: StrictBool | None = None
    breakfast_start: Clock
    breakfast_end: Clock
    breakfast_duration_minutes: Annotated[StrictInt, Field(gt=0)]
    service_minutes: Annotated[StrictInt, Field(gt=0)]
    service_minutes_source: str
    check_in_until: Clock | None = Field(default=None, exclude_if=lambda v: v is None)
    check_out_from: Clock | None = Field(default=None, exclude_if=lambda v: v is None)


class PlaceCandidate(Contract):
    experience_type: ExperienceType | None = Field(default=None, exclude_if=lambda value: value is None)
    dish_types: list[NonEmpty] | None = Field(default=None, exclude_if=lambda value: value is None)
    supported_meals: list[MealRole] | None = Field(default=None, exclude_if=lambda value: value is None)
    place_id: str
    google_place_id: str | None
    name: str
    category: str
    types: list[str]
    primary_taxonomy: Taxonomy | None = Field(default=None, exclude_if=lambda value: value is None)
    taxonomy_tags: list[Taxonomy] = Field(default_factory=list, exclude_if=lambda value: not value)
    google_maps_url: str | None
    rating: Annotated[float, Field(ge=0, le=5)] | None
    user_rating_count: Minutes | None
    business_status: str | None
    photos: list[Photo]
    location: Location
    opening_hours: OpeningHours
    hours_known: StrictBool | None = Field(default=None, exclude_if=lambda value: value is None)
    always_open: StrictBool | None = Field(default=None, exclude_if=lambda value: value is None)
    visit_duration: VisitDuration
    suitability: Suitability
    constraints: PlaceConstraints
    cluster_id: int | None
    data_quality: DataQuality
    source: PlaceSource
    recommendation: PlaceRecommendation | None = None
    hotel_stay: HotelStayEvidence | None = None

    @model_serializer(mode="wrap")
    def compatible_payload(self, handler):
        payload = handler(self)
        if self.recommendation is None:
            payload.pop("recommendation", None)
        if self.hotel_stay is None:
            payload.pop("hotel_stay", None)
        return payload


class RecommendationReport(Model):
    exhausted: StrictBool
    request_count: Minutes
    request_limit: Minutes
    pool_size: Minutes
    quotas: dict[str, Minutes]
    exhausted_groups: list[str]
    warnings: list[str]

    @model_validator(mode="after")
    def totals(self):
        if self.request_count > self.request_limit or sum(self.quotas.values()) != self.pool_size:
            raise ValueError("Recommendation request and quota totals are inconsistent")
        if not set(self.exhausted_groups) <= self.quotas.keys():
            raise ValueError("Exhausted groups must exist in quotas")
        return self


class PlaceCandidates(Contract):
    """Storage envelope only; PlaceAgent still returns list[PlaceCandidate]."""
    places: list[PlaceCandidate]
    recommendation: RecommendationReport | None = None

    @model_serializer(mode="wrap")
    def compatible_payload(self, handler):
        payload = handler(self)
        if self.recommendation is None:
            payload.pop("recommendation", None)
        return payload


class CostRange(Model):
    min: Money
    max: Money

    @model_validator(mode="after")
    def ordered(self):
        if self.min > self.max:
            raise ValueError("min must be <= max")
        return self


class CurrencyCostRange(CostRange):
    currency: str


class CostedPlaceCandidate(Contract):
    place_id: str
    google_place_id: str | None
    name: str
    category: str
    types: list[str]
    address: str | None
    score_places: Annotated[StrictInt, Field(ge=0, le=100)]
    price_status: PriceStatus
    price_confidence_score: Confidence | None
    estimated_total_cost: CurrencyCostRange | None
    # Original admission-price text, preserved without parsing.
    admission_price_raw: str | None = None
    score_budget: float | None = None

    @model_validator(mode="after")
    def price_integrity(self):
        validate_price(self.price_status, self.estimated_total_cost, self.price_confidence_score)
        return self


class BudgetResult(Contract):
    """Named envelope of section 6; interfaces also retain Agent B's full output."""
    places: list[CostedPlaceCandidate]
    missing_costs: list[str]
    budget_reason: str


class PriceSnapshot(Model):
    """Agent C evidence plus normalized amounts for one activity or room-night booking."""
    source_status: PublishedPriceStatus | Literal["VERIFIED", "UNVERIFIED"]
    evaluated_status: PublishedPriceStatus | Literal["VERIFIED", "UNVERIFIED"]
    party_size: PositiveInt
    currency: Literal["VND"]
    normalized_min: int | float | None
    normalized_max: int | float | None
    booking_cost: CostRange | None
    confidence: Confidence
    source_urls: list[str]
    conditions: list[str]
    evidence: dict[str, JsonValue]
    evaluation_artifact_id: UUID | None = None

    @model_validator(mode="after")
    def valid_amounts(self):
        low, high = self.normalized_min, self.normalized_max
        if (low is None) != (high is None) or (low is not None and not 0 <= low <= high):
            raise ValueError("Normalized price requires ordered nonnegative bounds")
        if self.evaluated_status == "UNKNOWN" and (low is not None or self.booking_cost is not None):
            raise ValueError("Unknown evaluation cannot produce a booking cost")
        return self

    def matches_evaluation(self) -> bool:
        evidence = self.evidence
        exact_bounds = (evidence.get("booking_total_vnd"), evidence.get("booking_max_total_vnd"))
        booking_matches = (None in exact_bounds if self.booking_cost is None
                           else exact_bounds == (self.booking_cost.min, self.booking_cost.max))
        published_price = evidence.get("published_price")
        if published_price is not None and not isinstance(published_price, dict):
            return False
        published = (published_price or {}).get("default_rate") or {}
        if not isinstance(published, dict):
            return False
        sources = evidence.get("source_urls") or published.get("source_urls") or []
        conditions = evidence.get("conditions") or ([published["conditions"]] if "conditions" in published else [])
        return (
            booking_matches
            and evidence.get("price_status") == self.evaluated_status
            and (evidence.get("source_price_status") or self.evaluated_status) == self.source_status
            and (evidence.get("price_min"), evidence.get("price_max")) == (self.normalized_min, self.normalized_max)
            and evidence.get("confidence") == self.confidence
            and self.source_urls == sources
            and self.conditions == conditions
        )

    def group_cost(self) -> CostRange | None:
        if self.booking_cost is not None:
            return self.booking_cost
        if self.normalized_min is None:
            return None
        return CostRange(
            min=floor(Fraction(str(self.normalized_min)) * self.party_size),
            max=ceil(Fraction(str(self.normalized_max)) * self.party_size),
        )


class SharedPass(Model):
    """One ticket for several venues, charged once per ``valid_days`` consecutive days."""
    product_key: NonEmpty
    place_ids: list[NonEmpty] = Field(min_length=1)
    cost: CostRange
    valid_days: PositiveInt = 1


class PlanningPlace(Model):
    experience_type: ExperienceType | None = Field(default=None, exclude_if=lambda value: value is None)
    dish_types: list[NonEmpty] | None = Field(default=None, exclude_if=lambda value: value is None)
    place_id: str
    types: list[str]
    primary_taxonomy: Taxonomy | None = Field(default=None, exclude_if=lambda value: value is None)
    taxonomy_tags: list[Taxonomy] = Field(default_factory=list, exclude_if=lambda value: not value)
    activity_role: Literal["meal", "visit"] | None = Field(default=None, exclude_if=lambda value: value is None)
    suitable_time_slots: list[Literal["morning", "afternoon", "evening"]] = Field(default_factory=list, exclude_if=lambda v: not v)
    score_places: Annotated[StrictInt, Field(ge=0, le=100)]
    visit_duration_typical: Minutes
    estimated_total_cost: CurrencyCostRange
    price_status: PriceStatus
    price_confidence_score: Confidence | None
    latitude: Annotated[float, Field(ge=-90, le=90)]
    longitude: Annotated[float, Field(ge=-180, le=180)]
    cluster_id: int | None
    opening_hours: OpeningHours
    hours_known: StrictBool | None = Field(default=None, exclude_if=lambda value: value is None)
    always_open: StrictBool | None = Field(default=None, exclude_if=lambda value: value is None)
    constraints: PlaceConstraints | None = Field(default=None, exclude_if=lambda value: value is None)
    data_quality: DataQuality | None = Field(default=None, exclude_if=lambda value: value is None)
    budget_category: Literal["food", "attraction_tickets"] | None = Field(default=None, exclude_if=lambda value: value is None)
    meal_scores: dict[
        MealRole, Annotated[StrictInt, Field(ge=0, le=100)]
    ] | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def price_integrity(self):
        if self.primary_taxonomy == Taxonomy.hotel or self.primary_taxonomy is None and "hotel" in self.types:
            raise ValueError("Hotels must enter PlanningInput through hotel_candidates")
        if self.price_status == "UNKNOWN":
            raise ValueError("UNKNOWN prices cannot enter PlanningInput")
        validate_price(self.price_status, self.estimated_total_cost, self.price_confidence_score)
        return self


RoutingConfidence = Literal["HIGH", "MEDIUM", "LOW"]


class EstimatedRoutingProvenance(Model):
    status: Literal["ESTIMATED"] = "ESTIMATED"
    method: Literal["HAVERSINE"] = "HAVERSINE"
    road_distance_factor: Annotated[float, Field(ge=1)]
    speed_kmh: Annotated[float, Field(gt=0)]
    auxiliary_minutes: Minutes = Field(default=0, exclude_if=lambda value: value == 0)
    daily_distance_limit_m: PositiveInt | None = Field(default=None, exclude_if=lambda value: value is None)


class RoadRoutingProvenance(Model):
    status: Literal["ESTIMATED"] = "ESTIMATED"
    method: Literal["OSRM"] = "OSRM"
    source_url: str = Field(min_length=1)
    profile: str = Field(default="driving", pattern=r"^[a-zA-Z0-9_-]+$")
    network_mode: Literal["car", "motorbike", "walking", "bicycle"] = "car"
    exclude: list[str] = Field(default_factory=list, exclude_if=lambda value: not value)
    daily_distance_limit_m: PositiveInt | None = Field(default=None, exclude_if=lambda value: value is None)
    fallback: EstimatedRoutingProvenance | None = Field(default=None, exclude_if=lambda value: value is None)


RoutingProvenance = Annotated[EstimatedRoutingProvenance | RoadRoutingProvenance, Field(discriminator="method")]


class TravelMatrix(Model):
    locations: list[str] = Field(description="Canonical locations and optional reserved open boundaries. Open boundary rows and columns use model zeros.")
    mode: str
    unit: Literal["minutes", "m"]
    values: list[list[Minutes | None]]  # Null cells cannot be traversed.
    provenance: RoutingProvenance | None = None
    estimated_pairs: list[tuple[Minutes, Minutes]] = Field(default_factory=list, exclude_if=lambda value: not value)

    @model_serializer(mode="wrap")
    def compatible_payload(self, handler):
        payload = handler(self)
        if self.provenance is None:
            payload.pop("provenance", None)
        return payload

    @model_validator(mode="after")
    def square(self):
        n = len(self.locations)
        if len(set(self.locations)) != n or len(self.values) != n or any(len(row) != n for row in self.values):
            raise ValueError("Matrix must be square with unique locations")
        for index, place_id in enumerate(self.locations):
            if place_id in VIRTUAL_IDS and (
                any(value != 0 for value in self.values[index]) or any(row[index] != 0 for row in self.values)
            ):
                raise ValueError("Virtual endpoints require zero model travel in both directions")
        fallback = isinstance(self.provenance, RoadRoutingProvenance) and self.provenance.fallback
        if bool(self.estimated_pairs) != bool(fallback) or len(set(self.estimated_pairs)) != len(self.estimated_pairs):
            raise ValueError("Estimated pairs require matching fallback provenance")
        if any(i == j or i >= n or j >= n or self.values[i][j] is None
               or self.locations[i] in VIRTUAL_IDS or self.locations[j] in VIRTUAL_IDS
               for i, j in self.estimated_pairs):
            raise ValueError("Invalid estimated routing pair")
        return self


class Weights(Model):
    alpha: float
    beta: float
    gamma: float
    delta: float
    normalized: StrictBool


class Optimization(Model):
    objective: Literal["maximize_total_utility"]
    allow_optional_places_to_be_skipped: StrictBool
    cost_basis_hard_limit: Literal["max"]
    cost_basis_objective: Literal["midpoint"]
    prefer_meals: StrictBool = Field(default=False, exclude_if=lambda value: not value)
    budget_profile: Literal["legacy", "utilization", "economical", "no_target"] = Field(
        default="legacy", exclude_if=lambda value: value == "legacy")
    target_budget_percent: Annotated[StrictInt, Field(ge=1, le=100)] | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    allow_restaurant_repeats: StrictBool = Field(default=False, exclude_if=lambda value: not value)


class SolverConfig(Model):
    time_limit_seconds: Annotated[StrictInt, Field(gt=0)]
    random_seed: int
    max_retries: Minutes
    num_workers: Annotated[StrictInt, Field(ge=1, le=64)] = 1


class PlanningRoomRate(Model):
    room_occupancies: tuple[PositiveInt, ...] = Field(min_length=1)
    group_per_night: CostRange
    price_status: Literal["VERIFIED_PRICE", "VERIFIED_FREE", "DOCUMENTED_PRICE", "ESTIMATED", "ESTIMATED_FREE"]
    confidence: Confidence
    source_urls: list[str]
    evidence_type: NonEmpty
    dataset_sha256: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class PlanningHotel(Model):
    """One option in the solver, with a fixed nightly cost for the entire modeled party."""
    place_id: str
    name: str
    latitude: Annotated[float, Field(ge=-90, le=90)]
    longitude: Annotated[float, Field(ge=-180, le=180)]
    score: Annotated[StrictInt, Field(ge=0, le=100)]
    nightly_cost: Money
    currency: str
    check_in: Clock
    check_out: Clock
    breakfast_included: StrictBool
    breakfast_start: Clock
    breakfast_end: Clock
    breakfast_duration_minutes: Annotated[StrictInt, Field(gt=0)]
    service_minutes: Annotated[StrictInt, Field(gt=0)] | None = Field(default=None, exclude_if=lambda v: v is None)
    service_minutes_source: str | None = Field(default=None, exclude_if=lambda v: v is None)
    room_rate: PlanningRoomRate | None = None
    check_in_until: Clock | None = Field(default=None, exclude_if=lambda v: v is None)
    check_out_from: Clock | None = Field(default=None, exclude_if=lambda v: v is None)
    check_in_policy: str | None = Field(default=None, exclude_if=lambda v: v is None)
    schedule_basis: str | None = Field(default=None, exclude_if=lambda v: v is None)
    check_in_source_url: str | None = Field(default=None, exclude_if=lambda v: v is None)

    def service_duration(self, legacy_minutes: int) -> int:
        return self.service_minutes if self.service_minutes is not None else legacy_minutes

    @model_serializer(mode="wrap")
    def compatible_payload(self, handler):
        payload = handler(self)
        if self.room_rate is None:
            payload.pop("room_rate", None)
        return payload

    @model_validator(mode="after")
    def breakfast_fits(self):
        if self.check_in_until is not None and self.check_in_until < self.check_in:
            raise ValueError("Hotel check-in window must be ordered")
        if self.check_out_from is not None and self.check_out_from > self.check_out:
            raise ValueError("Hotel checkout window must be ordered")
        if self.room_rate is not None and self.nightly_cost != self.room_rate.group_per_night.max:
            raise ValueError("Hotel charge must match the room-rate estimate")
        if clock_minutes(self.breakfast_end) - clock_minutes(self.breakfast_start) < self.breakfast_duration_minutes:
            raise ValueError("hotel breakfast must fit its service window")
        return self


class RequiredPlaceGroup(Model):
    constraint_id: NonEmpty
    place_ids: list[NonEmpty]
    min_count: PositiveInt


class MapOnlyPlace(Model):
    place_id: str
    name: str
    latitude: Annotated[float, Field(ge=-90, le=90)]
    longitude: Annotated[float, Field(ge=-180, le=180)]


class BudgetRoleGuidance(Model):
    category: Literal["food", "accommodation", "attraction_tickets"]
    role: NonEmpty
    unit: NonEmpty
    reference_per_person_vnd: CostRange
    demand_count: Minutes
    below_band: Minutes
    within_band: Minutes
    above_band: Minutes
    unpriced: Minutes


class BudgetGuidance(Model):
    profile: Literal["utilization", "economical", "no_target"]
    target_group_vnd: CostRange | None = None
    category_reference_per_person_vnd: dict[str, Money] = Field(default_factory=dict)
    roles: list[BudgetRoleGuidance] = Field(default_factory=list)


class BaselineActivity(Model):
    """One visit or meal of the accepted itinerary that an edit starts from."""
    day: PositiveInt
    place_id: str
    kind: Literal["visit", "meal"]
    meal_type: str | None = None
    start_time: Clock
    keep: Literal["day", "time"] | None = Field(default=None, exclude_if=lambda value: value is None)


class BaselineReplacement(Model):
    """Swap one accepted activity for a named venue or any other matching one."""
    day: PositiveInt
    place_id: str
    kind: Literal["visit", "meal"]
    meal_type: str | None = None
    with_place_id: str | None = None
    taxonomy: Taxonomy | None = None
    service_tag: ServiceTag | None = None


class ItineraryBaseline(Model):
    activities: list[BaselineActivity] = Field(default_factory=list)
    replacements: list[BaselineReplacement] = Field(default_factory=list)
    fixed_days: list[PositiveInt] = Field(default_factory=list, description="Days that accept no new activity.")
    adaptable_days: list[PositiveInt] = Field(
        default_factory=list, description="Days whose own settings changed, where keeping old stops matters less.")
    hotel_id: str | None = None
    keep_hotel: StrictBool = False
    spending_target_vnd: PositiveInt | None = Field(
        default=None, exclude_if=lambda value: value is None,
        description="Expected trip cost to aim for after the user raised the budget.")

    @model_validator(mode="after")
    def consistent_keeps(self):
        if self.keep_hotel and self.hotel_id is None:
            raise ValueError("Keeping the hotel requires an accepted hotel")
        slots = {(item.day, item.place_id, item.kind, item.meal_type) for item in self.activities}
        if len(slots) != len(self.activities):
            raise ValueError("Baseline activities must be distinct")
        if any((item.day, item.place_id, item.kind, item.meal_type) in slots for item in self.replacements):
            raise ValueError("A replaced activity cannot stay in the baseline")
        return self


ExclusionReason = Literal[
    "not_selected", "avoided", "unsupported_group", "map_only", "shared_purchase_unsupported",
    "boat_transit_unsupported", "price_missing", "normalized_price_missing", "zero_cost_without_free_status",
    "role_score_missing", "lodging_ineligible", "road_route_unavailable",
]


class RoutingQuality(Model):
    """How far the travel times rest on a road network instead of straight-line estimates."""
    confidence: RoutingConfidence
    network_pairs: Minutes
    estimated_pairs: Minutes
    unavailable_pairs: Minutes


class PlanningInput(Contract):
    # Why an evaluated candidate cannot be scheduled. Absent in older inputs.
    candidate_exclusions: dict[str, ExclusionReason] = Field(default_factory=dict, exclude_if=lambda value: not value)
    routing_quality: RoutingQuality | None = Field(default=None, exclude_if=lambda value: value is None)
    budget_guidance: BudgetGuidance | None = Field(default=None, exclude_if=lambda value: value is None)
    road_access_points: dict[str, RoadAccess] = Field(default_factory=dict, exclude_if=lambda value: not value)
    map_only_places: list[MapOnlyPlace] = Field(default_factory=list, exclude_if=lambda value: not value)
    routing_omissions: list[str] = Field(default_factory=list, exclude_if=lambda value: not value)
    required_place_groups: list[RequiredPlaceGroup] = Field(default_factory=list, exclude_if=lambda v: not v)
    trip_id: UUID
    budget: PlanningBudget
    candidate_places: list[PlanningPlace]
    must_visit_place_ids: list[str]
    avoid_place_ids: list[str]
    time_constraints: TimeConstraints
    travel_time_matrix: TravelMatrix
    travel_distance_matrix: TravelMatrix
    weights: Weights
    optimization: Optimization
    solver_config: SolverConfig
    hotel_candidates: list[PlanningHotel] = Field(default_factory=list)
    hotel_nights: Minutes = 0
    travel_cost_per_km: Money | None = None  # Historical solver inputs only.
    hotel_service_minutes: Annotated[StrictInt, Field(gt=0)] = 15
    interest_types: dict[str, list[str]] = Field(default_factory=dict)
    target_activities_per_day: Minutes | None = None
    price_snapshots: dict[str, PriceSnapshot] = Field(default_factory=dict, exclude_if=lambda value: not value)
    shared_passes: list[SharedPass] = Field(default_factory=list, exclude_if=lambda value: not value)
    price_limits: list[PlacePriceLimit] = Field(default_factory=list, exclude_if=lambda value: not value)
    meal_requirements: list[PlaceMealRequirement] = Field(default_factory=list, exclude_if=lambda value: not value)
    revisit_counts: dict[str, Annotated[StrictInt, Field(ge=2, le=14)]] = Field(
        default_factory=dict, exclude_if=lambda value: not value)
    visit_requirements: list[PlaceVisitRequirement] = Field(default_factory=list, exclude_if=lambda value: not value)
    baseline: ItineraryBaseline | None = Field(default=None, exclude_if=lambda value: value is None)

    @field_validator("interest_types")
    @classmethod
    def valid_interest_mappings(cls, value):
        for interest, tags in value.items():
            if not set(tags) <= PLANNING_TAXONOMIES:
                raise ValueError(f"Invalid taxonomy mapping for {interest}")
        return value

    def check_execution_contract(self):
        PlanningBudget.model_validate(self.budget)
        nested = self.time_constraints.meal_requirements
        if nested:
            expected = Counter(item.model_dump_json() for item in nested)
            bound = Counter(MealRequirement.model_validate(item.model_dump(exclude={"place_id"})).model_dump_json()
                            for item in self.meal_requirements)
            if expected != bound:
                raise ValueError("Planning meal requirements differ from TimeConstraints")
        if len({cap.id for cap in self.price_limits}) != len(self.price_limits):
            raise ValueError("Planning price limit IDs must be unique")
        for requirement in [*self.meal_requirements, *self.price_limits, *self.visit_requirements]:
            if requirement.place_id is not None and not requirement.place_reference:
                raise ValueError("Planning requirement has an invalid place binding")

    @model_validator(mode="after")
    def consistent(self):
        self.check_execution_contract()
        times, distances = self.travel_time_matrix, self.travel_distance_matrix
        if times.unit != "minutes" or distances.unit != "m":
            raise ValueError("matrix units must be minutes and m respectively")
        if times.locations != distances.locations or times.mode != distances.mode:
            raise ValueError("matrix locations/order and modes must agree")
        if not self.road_access_points.keys() <= set(times.locations) - VIRTUAL_IDS:
            raise ValueError("Road access points require real matrix locations")
        if times.provenance != distances.provenance:
            raise ValueError("matrix provenance must agree")
        if times.estimated_pairs != distances.estimated_pairs or any(
            (time is None) != (distance is None)
            for time_row, distance_row in zip(times.values, distances.values)
            for time, distance in zip(time_row, distance_row)
        ):
            raise ValueError("matrix availability and fallback pairs must agree")
        ids = [place.place_id for place in self.candidate_places]
        if not self.revisit_counts.keys() <= set(ids):
            raise ValueError("Revisit requirements must bind to candidate IDs")
        durations = {place.place_id: place.visit_duration_typical for place in self.candidate_places}
        fares = {place.place_id: (place.estimated_total_cost.min, place.estimated_total_cost.max)
                 for place in self.candidate_places if place.activity_role != "meal"}
        covered = [key for ticket in self.shared_passes for key in ticket.place_ids]
        if (len(covered) != len(set(covered))
                or len({ticket.product_key for ticket in self.shared_passes}) != len(self.shared_passes)
                or any(fares.get(key) != (ticket.cost.min, ticket.cost.max)
                       for ticket in self.shared_passes for key in ticket.place_ids)):
            raise ValueError("A shared pass needs unique visit candidates priced at the pass cost")
        for item in self.visit_requirements:
            if item.place_reference and item.is_hard and item.place_id not in durations:
                raise ValueError("Mandatory visit requirements must bind to candidate IDs")
            if item.duration_minutes is not None and item.place_id in durations and (
                    durations[item.place_id] != item.duration_minutes):
                raise ValueError("Candidate duration differs from the requested visit duration")
        if self.baseline is not None:
            days = {day.day for day in self.time_constraints.days}
            used = {item.place_id for item in self.baseline.activities}
            used.update(item.with_place_id for item in self.baseline.replacements if item.with_place_id)
            if not used <= durations.keys():
                raise ValueError("Baseline activities must be candidates")
            if not {item.day for item in [*self.baseline.activities, *self.baseline.replacements]} | {
                    *self.baseline.fixed_days, *self.baseline.adaptable_days} <= days:
                raise ValueError("Baseline days must belong to the trip")
            if self.baseline.hotel_id and self.baseline.hotel_id not in {h.place_id for h in self.hotel_candidates}:
                raise ValueError("Baseline hotel must be a candidate")
        for group in self.required_place_groups:
            if (not set(group.place_ids) <= set(ids) or len(set(group.place_ids)) != len(group.place_ids)
                    or len(group.place_ids) < group.min_count):
                raise ValueError("Required group lacks distinct eligible places")
        if len(set(ids)) != len(ids) or set(ids) & VIRTUAL_IDS or not set(ids) <= set(times.locations):
            raise ValueError("candidate IDs must be unique and present in matrices")
        if not set(self.must_visit_place_ids) <= set(ids):
            raise ValueError("must visit IDs must be candidates")
        if set(self.must_visit_place_ids) & set(self.avoid_place_ids):
            raise ValueError("must visit and avoid IDs conflict")
        hotel_ids = [h.place_id for h in self.hotel_candidates]
        if (len(set(hotel_ids)) != len(hotel_ids) or set(hotel_ids) & (set(ids) | VIRTUAL_IDS)
                or not set(hotel_ids) <= set(times.locations)):
            raise ValueError("hotel IDs must be unique, separate from activities and present in matrices")
        if self.hotel_candidates:
            if not 1 <= self.hotel_nights < len(self.time_constraints.days):
                raise ValueError("hotel nights must be between 1 and days - 1")
        elif self.hotel_nights:
            raise ValueError("hotel nights require hotel candidates")
        for day in self.time_constraints.days:
            start, end = day_endpoints(day, self.hotel_nights)
            if start == VIRTUAL_END or end == VIRTUAL_START:
                raise ValueError("Virtual endpoints must match their boundary")
            if any(key is not None and key not in times.locations for key in (start, end)):
                raise ValueError("day endpoints must be present in matrices")
        if any(h.currency != self.budget.currency for h in self.hotel_candidates) or any(
            p.estimated_total_cost.currency != self.budget.currency for p in self.candidate_places
        ):
            raise ValueError("all modeled costs must use the budget currency")
        return self


class Activity(Model):
    place_id: str
    types: list[str]
    arrival_time: Clock
    start_time: Clock
    departure_time: Clock
    travel_minutes_from_previous: Minutes | None = Field(description="Travel from the previous point; null when unknown, including an open start.")
    estimated_total_cost: CostRange | None
    price_status: PriceStatus
    kind: Literal["visit", "meal", "hotel_breakfast", "check_in", "check_out"] | None = None
    meal_type: str | None = None
    # Ticket shared with other visits. Later visits it covers cost nothing.
    shared_pass_key: str | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def time_order(self):
        if not self.arrival_time <= self.start_time <= self.departure_time:
            raise ValueError("activity must satisfy arrival <= start <= departure within one day")
        return self


    @model_validator(mode="after")
    def cost_status(self):
        validate_cost_status(self.price_status, self.estimated_total_cost)
        return self


class DayTimeBlock(Model):
    kind: Literal["rest", "free_time"]
    start_time: Clock
    end_time: Clock | None = None

    @model_validator(mode="after")
    def ordered(self):
        if self.end_time is None and self.kind != "free_time":
            raise ValueError("Rest requires a bounded interval")
        if self.end_time is not None and self.start_time >= self.end_time:
            raise ValueError("Time blocks require positive duration")
        return self


class ItineraryDay(Model):
    day: int
    date: date | None
    activities: list[Activity]
    day_total_cost: CostRange | None
    price_status: PriceStatus
    start_location_id: str | None = None
    end_location_id: str | None = None
    return_time: Clock | None = Field(default=None, description="Modeled arrival at the end location when the final leg is known to the model.")
    return_travel_minutes: Minutes | None = Field(default=None, description="Travel to the end location; null when the final leg touches an open boundary.")
    departure_time: Clock | None = Field(default=None, exclude_if=lambda v: v is None)
    time_blocks: list[DayTimeBlock] = Field(default_factory=list, exclude_if=lambda v: not v)


    @model_validator(mode="after")
    def cost_status(self):
        validate_cost_status(self.price_status, self.day_total_cost)
        return self


class Summary(Model):
    total_scheduled_places: Minutes
    total_cost: CostRange | None
    price_status: PriceStatus
    total_travel_minutes: Minutes
    objective_value: float | None
    summary_message: str


    @model_validator(mode="after")
    def cost_status(self):
        validate_cost_status(self.price_status, self.total_cost)
        return self


class DroppedPlace(Model):
    place_id: str
    reason: str


class Diagnostics(Model):
    solver_status: SolverStatus
    optimality_proven: StrictBool
    unsatisfied_constraints: list[str]
    warnings: list[str]
    native_solver_status: Literal["OPTIMAL", "FEASIBLE", "INFEASIBLE", "UNKNOWN", "MODEL_INVALID"] | None = None


class RoutingLeg(Model):
    day: PositiveInt
    from_place_id: str
    to_place_id: str
    duration_minutes: Minutes
    distance_m: Minutes
    method: Literal["OSRM", "HAVERSINE", "COLOCATED"]

    @property
    def confidence(self) -> RoutingConfidence:
        return "LOW" if self.method == "HAVERSINE" else "HIGH"


class RoutingEstimate(Model):
    mode: str
    total_distance_m: Money
    provenance: RoutingProvenance
    legs: list[RoutingLeg] | None = Field(default=None, exclude_if=lambda value: value is None)


class Itinerary(Contract):
    road_access_points: dict[str, RoadAccess] = Field(default_factory=dict, exclude_if=lambda value: not value)
    map_only_places: list[MapOnlyPlace] = Field(default_factory=list, exclude_if=lambda value: not value)
    trip_id: UUID
    status: SolverStatus
    currency: str
    days: list[ItineraryDay]
    summary: Summary
    dropped_places: list[DroppedPlace]
    relaxation_suggestions: list["RelaxationProposal"]
    diagnostics: Diagnostics
    selected_hotel_id: str | None = None
    hotel_nights: Minutes = 0
    routing_estimate: RoutingEstimate | None = Field(default=None, exclude_if=lambda value: value is None)
    price_snapshots: dict[str, PriceSnapshot] = Field(default_factory=dict, exclude_if=lambda value: not value)
    budget_cost_categories: list[Literal["food", "accommodation", "attraction_tickets", "local_transport"]] | None = Field(
        default=None, exclude_if=lambda value: value is None)


    @model_validator(mode="after")
    def solver_status_consistent(self):
        if self.status != self.diagnostics.solver_status:
            raise ValueError("status and solver_status differ")
        return self


class RelaxationProposal(Model):
    constraint_type: str
    description: str
    payload: dict[str, object]


class Finding(Model):
    type: str
    rule: str
    severity: Literal["hard", "soft", "info"]
    message: str
    day: int | None = None
    place_id: str | None = None
    actual: int | str | None = None
    expected: int | str | None = None
    target: int | None = None
    limit: int | None = None
    deadline: Clock | None = None
    cost_basis: str | None = None


class Recomputed(Model):
    cost_in_scope: CostRange
    budget_limit: Money | None
    total_travel_minutes: Minutes
    total_scheduled_places: Minutes


class ValidationResult(Contract):
    trip_id: UUID
    is_valid: StrictBool
    violations: list[Finding]
    warnings: list[Finding]
    checked_rules: list[str]
    recomputed: Recomputed
    suggested_action: Literal["accept", "replan", "ask_user", "fail"]
    requirement_results: dict[str, Literal["satisfied", "violated", "unknown", "not_applicable"]] = Field(
        default_factory=dict, exclude_if=lambda value: not value)

    def covers_required_conditions(self, planning_input):
        return (
            all(self.requirement_results.get(item.requirement_id) == "satisfied"
                for item in [*planning_input.meal_requirements, *planning_input.visit_requirements] if item.is_hard)
            and all(self.requirement_results.get(f"price:{item.id}") == "satisfied"
                    or (item.quantifier == "all" and not item.place_reference and
                        self.requirement_results.get(f"price:{item.id}") == "not_applicable")
                    for item in planning_input.price_limits if item.is_hard)
        )

    @model_validator(mode="after")
    def findings_consistent(self):
        if any(f.severity != "hard" for f in self.violations):
            raise ValueError("violations must be hard")
        if any(f.severity == "hard" for f in self.warnings):
            raise ValueError("warnings must be soft or info")
        required = {"input_integrity", "price_integrity", "travel_time", "overlap", "opening_hours",
                    "visit_duration", "day_start_window", "day_end_window", "meal_window", "activity_count",
                    "rest_time", "must_visit", "budget", "summary_consistency"}
        if self.is_valid and (self.violations or not required <= set(self.checked_rules)):
            raise ValueError("is_valid requires no violations and all 14 rules in section 8.4")
        if self.suggested_action == "accept" and not self.is_valid:
            raise ValueError("accept requires is_valid")
        return self


class QuestionOption(Model):
    option_id: NonEmpty
    city: str
    province: str | None = None
    country: str | None = None
    reason: str | None = None
    candidate_id: NonEmpty | None = None
    rank: PositiveInt | None = None


class QuestionItem(Model):
    no: StrictInt = Field(ge=1, le=3)
    fields: list[NonEmpty] = Field(min_length=1)
    text: NonEmpty


class PendingQuestion(Model):
    question: NonEmpty
    fields: list[str]
    items: list[QuestionItem] = Field(default_factory=list, max_length=3)
    kind: QuestionKind = "trip_request"
    options: list[QuestionOption] = Field(default_factory=list)
    question_id: UUID | None = None
    episode_id: UUID | None = None
    status: Literal["legacy", "open", "answered", "cancelled", "superseded"] = "legacy"
    intent_snapshot: SelectionIntent = "UNSPECIFIED"
    round: PositiveInt | None = None
    constraint_proposal: ConstraintProposal | None = None
    interaction: dict | None = None
    resolves_conflict: StrictBool = False  # Settled answers contradict each other, so they may be asked about again.

    @model_serializer(mode='wrap')
    def compatible_payload(self, handler):
        data = handler(self)
        if not self.items:
            # Preserve immutable snapshots and idempotent legacy receipt comparisons.
            data.pop('items', None)
        if self.interaction is None:
            data.pop("interaction", None)
        if not self.resolves_conflict:
            data.pop("resolves_conflict", None)
        return data

    @model_validator(mode="after")
    def unique_option_ids(self):
        if self.items:
            fields = [field for item in self.items for field in item.fields]
            if fields != self.fields or len(set(fields)) != len(fields):
                raise ValueError('Question items must partition the ordered fields')
            if (self.kind == 'destination_choice' or self.constraint_proposal) and len(self.items) != 1:
                raise ValueError('Selection and confirmation require a dedicated question')
            for no, item in enumerate(self.items, 1):
                if item.no != no or len(item.text.splitlines()) != 1:
                    raise ValueError('Question items must be consecutive single lines')
            # A single question is issued without a number; saved conversations may still hold "1. ...".
            wordings = {'\n'.join(f'{i.no}. {i.text}' for i in self.items)}
            if len(self.items) == 1:
                wordings.add(self.items[0].text)
            if self.question not in wordings:
                raise ValueError('Question text must match its numbered snapshot')
        if self.kind == "planning_interaction":
            from ai.schemas.interaction_contracts import InteractionQuestion

            if self.interaction is None:
                raise ValueError("planning question requires typed interaction")
            interaction = InteractionQuestion.model_validate(self.interaction)
            if interaction.question_id != self.question_id or interaction.fields != self.fields:
                raise ValueError("planning question envelope differs from its interaction")
            self.interaction = interaction.model_dump(mode="json")
        elif self.interaction is not None:
            raise ValueError("interaction belongs to a planning question")
        option_ids = [option.option_id for option in self.options]
        if len(option_ids) != len(set(option_ids)):
            raise ValueError("question option_id values must be unique")
        if self.status != "legacy":
            if self.question_id is None or self.episode_id is None or self.round is None:
                raise ValueError("canonical question requires identity, episode and round")
            if not self.fields or any(not f.strip() for f in self.fields) or len(set(self.fields)) != len(self.fields):
                raise ValueError("canonical question requires unique nonempty fields")
            if self.kind == "destination_choice":
                if not self.options or any(not o.candidate_id or not o.rank or not o.reason or not o.reason.strip() for o in self.options):
                    raise ValueError("choice requires candidate identities, ranks and reasons")
                for key in ("candidate_id", "rank"):
                    values = [getattr(o, key) for o in self.options]
                    if len(values) != len(set(values)):
                        raise ValueError(f"duplicate option {key}")
            elif self.options:
                raise ValueError("only destination_choice has candidate options")
            if self.constraint_proposal and (self.kind not in {"destination_info", "trip_request"} or not set(self.constraint_proposal.fields) <= set(self.fields)):
                raise ValueError("constraint proposal must belong to destination_info fields")
        return self

    @property
    def counter_group(self):
        if self.kind == "planning_interaction":
            return "planning_interaction"
        return "trip_request" if self.kind == "trip_request" else "destination"

    def require_actionable(self):
        # Revalidation also catches callers that mutated an existing model.
        question = type(self).model_validate(self.model_dump())
        if question.status != "open":
            raise ValueError("question is not open/actionable")
        return question


class AnswerHistory(Model):
    round: PositiveInt
    kind: QuestionKind = "trip_request"
    asked_fields: list[str]
    question: str
    answer_raw: str
    resolved_fields: list[str]
    declared_unknown_fields: list[str]
    answer_id: UUID | None = None
    episode_id: UUID | None = None
    question_id: UUID | None = None
    selected_option_id: NonEmpty | None = None
    confirmed_proposal_id: NonEmpty | None = None
    constraint_confirmed: StrictBool | None = None
    destination_update: Destination | None = None
    destination_action: DestinationAction = 'none'
    interaction: dict | None = None

    @model_serializer(mode="wrap")
    def compatible_payload(self, handler):
        data = handler(self)
        if self.interaction is None:
            data.pop("interaction", None)
        return data

    @model_validator(mode="after")
    def linked_identity(self):
        ids = (self.answer_id, self.episode_id, self.question_id)
        if any(v is not None for v in ids) and not all(v is not None for v in ids):
            raise ValueError("canonical answer requires answer, episode and question identity")
        if self.kind == "planning_interaction":
            from ai.schemas.interaction_contracts import InteractionAnswer

            if self.interaction is None or self.answer_id is None:
                raise ValueError("planning answer requires canonical identity and typed action")
            interaction = InteractionAnswer.model_validate(self.interaction)
            if interaction.question_id != self.question_id:
                raise ValueError("planning answer question identity differs")
            self.interaction = interaction.model_dump(mode="json")
        elif self.interaction is not None:
            raise ValueError("interaction belongs to a planning answer")
        if self.selected_option_id and self.kind != "destination_choice":
            raise ValueError("selection requires destination_choice")
        if (self.confirmed_proposal_id is None) != (self.constraint_confirmed is None):
            raise ValueError("constraint confirmation requires proposal identity and decision")
        if (self.selected_option_id or self.confirmed_proposal_id) and self.answer_id is None:
            raise ValueError("selection/confirmation requires canonical identity")
        if self.destination_update is not None:
            d = self.destination_update
            if self.kind != 'destination_choice' or self.answer_id is None or self.selected_option_id:
                raise ValueError('destination update requires a canonical non-option choice response')
            if not ((d.selection_intent == 'EXPLICIT' and d.selection_authority == 'USER' and d.city and d.city.strip())
                    or (d.selection_intent in {'ANY_DESTINATION', 'USER_UNKNOWN'}
                        and d.selection_authority == 'USER')
                    or (d.selection_intent == 'DELEGATE_SELECTION'
                        and d.selection_authority in {'USER', 'AGENT'})):
                raise ValueError('destination update requires a parser-confirmed intent')
        return self

    def validate_for(self, question: PendingQuestion):
        question.require_actionable()
        if self.answer_id is None or self.question_id != question.question_id or self.episode_id != question.episode_id:
            raise ValueError("stale or cross-episode answer")
        if (self.kind, self.round, self.question, self.asked_fields) != (question.kind, question.round, question.question, question.fields):
            raise ValueError("answer snapshot differs from question")
        if not set(self.resolved_fields + self.declared_unknown_fields) <= set(question.fields):
            raise ValueError("answer fields outside question")
        if set(self.resolved_fields) & set(self.declared_unknown_fields):
            raise ValueError("field cannot be resolved and unknown")
        if question.kind == "planning_interaction":
            from ai.schemas.interaction_contracts import InteractionAnswer, InteractionQuestion

            issued = InteractionQuestion.model_validate(question.interaction)
            submitted = InteractionAnswer.model_validate(self.interaction)
            submitted.validate_for(issued)
        if question.kind == 'destination_choice':
            if self.selected_option_id is not None:
                if self.selected_option_id not in {o.option_id for o in question.options}:
                    raise ValueError('unknown option')
                if self.destination_update is not None:
                    raise ValueError('option and new destination are mutually exclusive')
            elif (self.destination_update is None and 'destination.city' not in self.declared_unknown_fields
                  and self.destination_action == 'none'):
                raise ValueError('missing option or parser-confirmed destination response')
        if question.constraint_proposal:
            if self.confirmed_proposal_id != question.constraint_proposal.proposal_id or self.constraint_confirmed is None:
                raise ValueError("proposal requires explicit confirmation decision")
        elif self.confirmed_proposal_id is not None:
            raise ValueError("question has no constraint proposal")
        return self


class DestinationEpisode(SelectionPolicy):
    episode_id: UUID
    request_id: UUID
    status: Literal["active", "completed", "failed"] = "active"
    destination_round: Minutes = 0
    # Advisory limit for information gathering; candidate choices may continue.
    max_destination_rounds: Minutes = DEFAULT_MAX_DESTINATION_ROUNDS
    final_resolve_status: Literal["not_started", "claimed", "completed"] = "not_started"
    final_resolve_id: UUID | None = None
    final_resolve_result: DestinationResult | None = None

    @model_validator(mode="after")
    def consistent(self):
        if (self.final_resolve_status == "not_started") != (self.final_resolve_id is None):
            raise ValueError("final resolve identity/state mismatch")
        if (self.final_resolve_status == "completed") != (self.final_resolve_result is not None):
            raise ValueError("completed final resolve requires persisted result")
        return self

    def default_candidate(self):
        """Historical final-resolve records never grant selection permission."""
        raise ValueError('Automatic destination defaults are no longer authorized')


class Attempt(Model):
    attempt: int
    step: Step
    random_seed: int
    time_limit_seconds: Annotated[StrictInt, Field(gt=0)]
    result: Literal["accepted", "hard_violation", "infeasible", "error"]
    violations: list[str]
    itinerary_id: UUID | None
    validation_result_id: UUID | None


class WorkflowError(Model):
    step: Step
    code: Literal["llm_output_invalid", "external_api_error", "planning_input_inconsistent", "solver_error", "validator_internal_error"]
    message: str
    retryable: StrictBool


class ArtifactReferences(Model):
    trip_request_id: UUID | None = None
    destination_result_id: UUID | None = None
    time_constraints_id: UUID | None = None
    candidates_id: UUID | None = None
    costed_candidates_id: UUID | None = None
    planning_input_id: UUID | None = None
    itinerary_id: UUID | None = None
    validation_result_id: UUID | None = None


class WorkflowState(Contract):
    """Small runtime references/counters; histories and payloads are persisted separately."""
    request_id: UUID
    trip_id: UUID
    status: Literal["parsing", "clarifying", "planning", "validating", "awaiting_relaxation", "completed", "failed"]
    current_step: Step
    completed_steps: list[Step]
    artifacts: ArtifactReferences
    clarification_round: Minutes
    max_clarification_rounds: Minutes = 3
    destination_round: Minutes = 0
    max_destination_rounds: Minutes = DEFAULT_MAX_DESTINATION_ROUNDS
    destination_episode: DestinationEpisode | None = None
    pending_fields: list[str]
    retry_count: Minutes

    @model_validator(mode="before")
    @classmethod
    def legacy_destination_budget(cls, value):
        # Some snapshots predate the mirrored episode fields. Inherit a stored
        # value on the missing side; never overwrite two explicitly stored values.
        if isinstance(value, dict) and isinstance(value.get('destination_episode'), dict):
            value = dict(value)
            episode = dict(value['destination_episode'])
            for field in ('destination_round', 'max_destination_rounds'):
                if field not in value and field in episode:
                    value[field] = episode[field]
                elif field in value and field not in episode:
                    episode[field] = value[field]
            value['destination_episode'] = episode
        return value

    @model_validator(mode="after")
    def clarification_consistent(self):
        if self.clarification_round > self.max_clarification_rounds:
            raise ValueError("clarification limit exceeded")
        # Choices are exempt from the information cap; lowering configuration
        # must also preserve already-consumed rounds and actionable questions.
        if self.destination_episode:
            episode = self.destination_episode
            if episode.request_id != self.request_id:
                raise ValueError("episode belongs to another workflow")
            if (self.destination_round, self.max_destination_rounds) != (episode.destination_round, episode.max_destination_rounds):
                raise ValueError("workflow destination budget must mirror episode")
        return self


def clock_minutes(value: str) -> int:
    hours, minutes = map(int, value.split(":"))
    return hours * 60 + minutes


def validate_price(status, cost, confidence):
    if status == "UNKNOWN":
        if cost is not None:
            raise ValueError("UNKNOWN price must remain null")
    elif cost is None:
        raise ValueError("known price requires cost range")
    elif status in {"VERIFIED_FREE", "ESTIMATED_FREE"}:
        if cost.min != 0 or cost.max != 0:
            raise ValueError("Free status requires zero cost")
    elif cost.max == 0:
        raise ValueError("zero cost requires a free status")
    if status == "ESTIMATED" and confidence is None:
        raise ValueError("ESTIMATED price requires confidence")


def validate_cost_status(status, cost):
    if status == "UNKNOWN":
        if cost is not None:
            raise ValueError("UNKNOWN cost must be null")
    elif cost is None:
        raise ValueError("known cost requires range")
    elif status in {"VERIFIED_FREE", "ESTIMATED_FREE"}:
        if cost.min != 0 or cost.max != 0:
            raise ValueError("Free status requires zero cost")
    elif cost.max == 0:
        raise ValueError("ESTIMATED cost requires a positive upper bound")
