"""Standalone contracts for evaluating Agent B candidates."""
from datetime import date as LocalDate, datetime
from enum import StrEnum
from fractions import Fraction
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, field_validator, model_serializer, model_validator

from ai.planning.place_references import match_place_references, required_place_references
from shared.contracts import (
    BudgetGuidance, Contract, CostRange, DestinationResult, PlaceCandidate, RecommendationReport, RoomRequirement, TimeConstraints,
    TripRequest, PublishedPriceStatus, PriceLimitStatus, Unit,
)


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Group(StrEnum):
    FOOD = "FOOD"
    ACCOMMODATION = "ACCOMMODATION"
    SIGHTSEEING = "SIGHTSEEING"
    TRANSPORT = "TRANSPORT"


BUDGET_GROUPS = (Group.FOOD, Group.ACCOMMODATION, Group.SIGHTSEEING)


class Priority(StrEnum):
    VERY_HIGH = "VERY_HIGH"
    HIGH = "HIGH"
    NORMAL = "NORMAL"
    LOW = "LOW"
    VERY_LOW = "VERY_LOW"


class PriceStatus(StrEnum):
    VERIFIED_FREE = "VERIFIED_FREE"
    VERIFIED = "VERIFIED"
    VERIFIED_PRICE = "VERIFIED_PRICE"
    DOCUMENTED_PRICE = "DOCUMENTED_PRICE"
    ESTIMATED = "ESTIMATED"
    ESTIMATED_FREE = "ESTIMATED_FREE"
    UNVERIFIED = "UNVERIFIED"
    UNKNOWN = "UNKNOWN"


Count = Annotated[StrictInt, Field(ge=0)]
PositiveCount = Annotated[StrictInt, Field(gt=0)]
Confidence = Annotated[float, Field(ge=0, le=1)]
PriceAmount = Annotated[StrictInt, Field(ge=0, le=2**63 - 1)]
NonEmpty = Annotated[str, Field(min_length=1, pattern=r"\S")]
PublishedStatus = PublishedPriceStatus


class PublishedReference(Model):
    id: NonEmpty
    place: NonEmpty


class PublishedRate(Model):
    min_vnd: PriceAmount | None
    max_vnd: PriceAmount | None
    currency: Literal["VND"]
    unit: NonEmpty
    service_scope: NonEmpty
    price_status: PublishedStatus
    confidence: Literal["HIGH", "MEDIUM", "LOW", "NONE"]
    evidence_type: NonEmpty
    source_urls: list[str]
    references: list[PublishedReference]
    reason: NonEmpty
    conditions: NonEmpty
    requires_conditions: StrictBool
    shared_cost_key: NonEmpty | None
    catalog_warning: str | None

    @field_validator("source_urls")
    @classmethod
    def valid_sources(cls, values):
        for value in values:
            url = urlsplit(value)
            if url.scheme not in ("http", "https") or not url.hostname:
                raise ValueError("Invalid source URL")
        return values

    @model_validator(mode="after")
    def valid_bounds(self):
        low, high = self.min_vnd, self.max_vnd
        status = self.price_status
        if status == "UNKNOWN":
            if (low, high, self.unit, self.confidence) != (None, None, "UNIT_UNKNOWN", "NONE"):
                raise ValueError("UNKNOWN requires null bounds, unknown unit and no confidence")
            return self
        if (low is None or high is None or low > high or self.confidence == "NONE"
                or self.unit == "UNIT_UNKNOWN"):
            raise ValueError("Known price requires ordered bounds, unit and confidence")
        if status in {"VERIFIED_FREE", "ESTIMATED_FREE"}:
            if (low, high) != (0, 0) or self.service_scope == "availability_or_identity_unresolved":
                raise ValueError("Free prices require zero bounds and resolved scope")
        elif high == 0 or self.unit == "VND_FREE" or (low == 0 and status != "ESTIMATED"):
            raise ValueError("Invalid non-free price interval")
        if status.startswith("VERIFIED_") and not self.source_urls:
            raise ValueError("Verified prices require sources")
        return self


class PublishedResolution(Model):
    route: NonEmpty
    llm_estimation_policy: NonEmpty
    shared_cost_key_candidate: NonEmpty | None
    reported_scope: NonEmpty | None
    target_unit: NonEmpty
    note: NonEmpty
    conditional_rates: list[dict]
    calculation: dict
    normalized_conditions: list[str]
    normalized_source_urls: list[str]
    review_source_urls: list[str]
    same_place_sample_conditions: list[dict]


class PublishedPrice(Model):
    schema_version: Annotated[StrictInt, Field(ge=1, le=1)]
    dataset_sha256: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    normalization_version: NonEmpty
    snapshot_as_of: NonEmpty
    audit_cohort: NonEmpty
    default_rate: PublishedRate
    resolution: PublishedResolution
    hotel_reference_occupancy: PositiveCount | None = None
    hotel_max_occupancy: PositiveCount | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_serializer(mode="wrap")
    def compatible_payload(self, handler):
        payload = handler(self)
        if self.hotel_reference_occupancy is None:
            payload.pop("hotel_reference_occupancy", None)
        return payload


class ConfirmedPass(CostRange):
    """Confirmed per-person fare for one purchase, covering these places."""
    product_key: str = Field(min_length=1)
    covered_place_ids: list[str] = Field(min_length=1)
    source: str = Field(min_length=1)


class PriceTripContext(Model):
    """Facts from upstream that do not depend on selecting an itinerary."""
    adults: Count | None
    children: Count | None
    children_ages: tuple[Count, ...]
    children_heights_cm: tuple[PositiveCount, ...] = Field(default=(), exclude_if=lambda value: not value)
    party_size: PositiveCount | None
    dates: tuple[LocalDate | None, ...]
    nights: Count
    destination_city: str | None
    destination_province: str | None
    activity_windows: tuple[tuple[int, int], ...]


class PriceSelection(Model):
    """Trip facts and optional details of the service being costed."""
    service_scope: str | None = None
    trip: PriceTripContext | None = None
    room_occupancies: tuple[PositiveCount, ...] = ()
    rate_index: Count | None = None
    conditions_confirmed: bool = False
    calculation_inputs: dict[str, str | int | bool] = Field(default_factory=dict)
    pass_purchase: ConfirmedPass | None = None
    outside_standard_scope: bool = False


def confirmed_lodging_nights(trip, accommodation_nights, *, trip_days=None):
    if trip.lodging_required is False:
        return 0
    if trip.lodging_nights is not None:
        return trip.lodging_nights
    if accommodation_nights is not None:
        return accommodation_nights
    # Approved default for an otherwise unspecified stay. Keep the request
    # unchanged so later date edits recompute this value.
    return max(trip_days - 1, 0) if trip_days is not None else None


class BudgetInput(Model):
    request: TripRequest
    destination: DestinationResult
    time_constraints: TimeConstraints
    places: list[PlaceCandidate]
    recommendation_report: RecommendationReport | None = None
    must_visit_place_ids: list[str] = Field(default_factory=list)
    price_selections: dict[str, PriceSelection] = Field(default_factory=dict)
    accommodation_nights: Count | None = None
    must_visit_resolutions: dict[str, str | None] | None = None

    def context_for_prices(
        self, activity_windows: tuple[tuple[int, int], ...], *, party_size: int | None, nights: int,
    ) -> PriceTripContext:
        travelers = self.request.travelers
        region = self.destination.selected_region
        return PriceTripContext(
            adults=travelers.adults, children=travelers.children, children_ages=tuple(travelers.children_ages),
            children_heights_cm=tuple(travelers.children_heights_cm),
            party_size=party_size, dates=tuple(day.date for day in self.time_constraints.days), nights=nights,
            destination_city=region.city if region else None, destination_province=region.province if region else None,
            activity_windows=activity_windows,
        )

    @property
    def confirmed_nights(self):
        return confirmed_lodging_nights(
            self.request.trip, self.accommodation_nights, trip_days=len(self.time_constraints.days))

    @model_validator(mode="after")
    def contract_matches(self):
        ids = {p.place_id for p in self.places}
        if len(ids) != len(self.places) or not self.price_selections.keys() <= ids:
            raise ValueError("Duplicate place or selection for an absent place")
        if self.must_visit_resolutions is not None and (
            not self.must_visit_resolutions.keys() <= set(required_place_references(self.request))
            or set(self.must_visit_resolutions.values()) - {None} - ids
        ):
            raise ValueError("Must-visit resolutions must link a requested reference to an active place")
        if self.must_visit_resolutions:
            matches = match_place_references(self.must_visit_resolutions, self.places)
            if any(identifier is not None and identifier not in matches[reference]
                   for reference, identifier in self.must_visit_resolutions.items()):
                raise ValueError("Must-visit resolution does not match the requested reference")
        days = self.time_constraints.days
        trip = self.request.trip
        if ((trip.start_date and trip.start_date != days[0].date)
                or (trip.end_date and trip.end_date != days[-1].date)
                or (trip.duration_days and trip.duration_days != len(days))
                or (self.confirmed_nights is not None and self.confirmed_nights >= len(days))):
            raise ValueError("Time constraints and trip dates or nights disagree")
        passes = {}
        covered = {}
        for selection in self.price_selections.values():
            purchase = selection.pass_purchase
            if purchase is None:
                continue
            existing = passes.setdefault(purchase.product_key, purchase)
            if existing != purchase:
                raise ValueError("Conflicting shared pass confirmations")
            for place_id in purchase.covered_place_ids:
                key = covered.setdefault(place_id, purchase.product_key)
                if key != purchase.product_key:
                    raise ValueError("Multiple confirmed purchases for one place")
        return self


class ActivityDemand(Model):
    role: str
    count: PositiveCount


class DayProposal(Model):
    day: PositiveCount
    meals: list[Literal["breakfast", "lunch", "dinner"]]
    snack: Count
    cafe: Count
    activities: list[ActivityDemand]


class GroupPriority(Model):
    group: Group
    level: Priority


class PreferenceAnalysis(Model):
    priorities: list[GroupPriority]
    days: list[DayProposal]
    lodging_nights: Count
    special_needs: list[str]
    room_requirement: RoomRequirement | None = None
    room_allocation_unclear: StrictBool = False

    @field_validator("room_requirement", mode="before")
    @classmethod
    def normalize_absent_room_requirement(cls, value):
        if value == {"room_count": None, "occupancies": []}:
            return None
        return value

    @model_serializer(mode="wrap")
    def compatible_payload(self, handler):
        payload = handler(self)
        if self.room_requirement is None:
            payload.pop("room_requirement", None)
        if not self.room_allocation_unclear:
            payload.pop("room_allocation_unclear", None)
        return payload


class SpendingWeight(Model):
    role: str
    weight: float
    reasoning: str = Field(min_length=1, max_length=1000)


class SpendingStrategy(Model):
    weights: list[SpendingWeight]


class PriceEstimate(Model):
    place_id: str
    reference_place_ids: list[str]
    similarity: Confidence
    estimated_price_min: PriceAmount | None
    estimated_price_max: PriceAmount | None
    price_unit: Unit | None
    reasoning: str = Field(min_length=1, max_length=1000)
    estimation_status: Literal["ESTIMATED", "INSUFFICIENT_EVIDENCE"]


class PriceEstimates(Model):
    places: list[PriceEstimate]


class CatalogPrice(Model):
    place_id: str
    name: str
    area_id: str | None
    primary_taxonomy: str | None
    category: str | None
    types: list[str]
    taxonomy_tags: list[str]
    price: dict | None
    embedding: str | None = None
    embedding_model: str | None = None
    updated_at: datetime | None = None

    @field_validator("price", mode="before")
    @classmethod
    def isolate_non_object_price(cls, value):
        return value if value is None or isinstance(value, dict) else {"agent_c_budget": None}


class FareLine(Model):
    """What one audience of the party pays: a unit fare and its number of travelers."""
    audience: Literal["adult", "child"]
    count: PositiveCount
    unit_min: Count
    unit_max: Count


class Price(Model):
    price_min: int | float | None = None
    price_max: int | float | None = None
    price_unit: Unit | None = None
    comparison_unit: Unit | None = None
    charge_scope: str | None = Field(default=None, exclude_if=lambda value: value is None)
    charge_unit: Unit | None = Field(default=None, exclude_if=lambda value: value is None)
    price_status: PriceStatus = PriceStatus.UNKNOWN
    confidence: Confidence = 0
    source_urls: list[str] = Field(default_factory=list)
    conditions: list[str] = Field(default_factory=list)
    shared_product_key: str | None = None
    shared_cost_key: str | None = None
    booking_total_vnd: int | None = None
    booking_max_total_vnd: int | None = None
    fare_lines: tuple[FareLine, ...] = Field(default=(), exclude_if=lambda value: not value)
    # Undiscounted fare per eater when young children lower the party average.
    per_diner_max_vnd: int | float | None = Field(default=None, exclude_if=lambda value: value is None)
    room_occupancies: tuple[PositiveCount, ...] = ()
    price_estimation_evidence: PriceEstimate | None = None
    published_price: PublishedPrice | None = None
    price_source: Literal["SUPABASE", "LEGACY", "LLM"] | None = None
    price_fallback_reason: str | None = None
    source_price_status: PriceStatus | None = Field(default=None, exclude_if=lambda value: value is None)
    price_selection: PriceSelection | None = Field(default=None, exclude_if=lambda value: value is None)
    catalog_price_updated_at: str | None = Field(default=None, exclude_if=lambda value: value is None)
    warnings: list[str] = Field(default_factory=list)

    @model_serializer(mode="wrap")
    def compatible_payload(self, handler):
        payload = handler(self)
        if not self.room_occupancies:
            payload.pop("room_occupancies", None)
        return payload


class BudgetRole(Model):
    group: Group
    role: str
    count: Count
    weight: float
    price_unit: Unit
    reference_budget: Count | None


class Rating(Model):
    role: str
    reference_budget: Count | None = None
    budget_score: float | None = None
    budget_rank: PositiveCount | None = None
    budget_status: Literal[
        "WITHIN_REFERENCE", "PARTIAL", "ABOVE_REFERENCE", "UNKNOWN_PRICE", "OUT_OF_SCOPE", "NO_REFERENCE"
    ]


class EvaluatedPlace(Price):
    place_id: str
    place_score: float | None
    must_visit: bool
    group: Group
    reference_budget: Count | None = None
    budget_score: float | None = None
    budget_rank: PositiveCount | None = None
    budget_status: str
    ratings: list[Rating]
    candidate: PlaceCandidate


class TripBudget(Model):
    guidance: BudgetGuidance | None = Field(default=None, exclude_if=lambda value: value is None)
    currency: Literal["VND"] = "VND"
    party_size: Count | None
    amount_basis: Literal["GROUP", "PERSON"] | None
    amount_period: Literal["DAY", "TRIP"] | None = None
    total_per_person: Count | None
    included_groups: list[Group]
    group_budgets: dict[Group, Count]
    unallocated_per_person: Count | None
    transport_reserve_per_person: Count | None = None  # Historical evaluations only.
    accommodation_nights: Count
    demand_counts: dict[str, Count]
    known_must_visit_min_per_person: int | float
    preference: PreferenceAnalysis
    spending_strategy: SpendingStrategy
    references: list[BudgetRole]
    warnings: list[str]


class RequiredCostAssessment(Model):
    """Exact VND bounds for known must-visit charges in the selected basis."""
    basis: Literal["GROUP", "PERSON"] | None
    budget_vnd: int | None
    allowed_vnd: Fraction | None
    known_min_vnd: Fraction
    known_max_vnd: Fraction
    confirmed_min_vnd: Fraction
    unpriced_place_ids: list[str]
    status: Literal["ABOVE_ALLOWED_BUDGET", "OVERRUN_RISK", "INCOMPLETE", "NO_KNOWN_OVERRUN"]


class BudgetDiagnostic(Model):
    code: Literal[
        "UNRESOLVED_MUST_VISIT", "MUST_VISIT_AVOID_CONFLICT", "MUST_VISIT_UNAVAILABLE",
        "MISSING_CANDIDATES", "CANDIDATES_UNAVAILABLE", "INSUFFICIENT_CANDIDATE_COVERAGE",
        "AVAILABILITY_UNCONFIRMED", "PRICE_UNAVAILABLE", "PRICE_NOT_COMPARABLE",
        "ABOVE_REFERENCE", "REFERENCE_OVERRUN_RISK", "REQUIRED_COST_ABOVE_ALLOWED_BUDGET",
        "REQUIRED_COST_OVERRUN_RISK",
    ]
    severity: Literal["WARNING", "BLOCKER", "CONFLICT"]
    required: bool
    group: Group | None = None
    role: str | None = None
    date: LocalDate | None = None
    window_minutes: tuple[int, int] | None = None
    place_ids: list[str] = Field(default_factory=list)
    must_visit_reference: str | None = None
    missing_slots: Count | None = None
    available_candidates: Count | None = None
    unconfirmed_candidates: Count | None = None
    reference_vnd: Count | None = None
    unmet_conditions: list[str] = Field(default_factory=list)
    facts_to_confirm: list[str] = Field(default_factory=list)


class SupplyGap(Model):
    """What the active pool lacks. Agent B can turn each row into one targeted search."""
    reason: Literal["MISSING_CANDIDATES", "MISSING_PRICES", "BELOW_SPENDING_TARGET"]
    group: Group
    role: str
    price_unit: Unit
    needed: PositiveCount
    available: Count
    missing: PositiveCount
    # Comparable price per person (or per person-night) that a new candidate should have.
    price_per_person_vnd: CostRange | None = None
    shortfall_group_vnd: Count | None = None
    exclude_place_ids: list[str] = Field(default_factory=list)
    unusable_place_ids: dict[str, str] = Field(default_factory=dict)


class LLMAttempt(Model):
    task: Literal["price_estimation", "budget_preferences", "spending_strategy"]
    attempt: PositiveCount
    outcome: Literal["SUCCESS", "FAILED", "NEEDS_INPUT"]
    latency_ms: Annotated[float, Field(ge=0)]
    token_usage: dict[str, Count] = Field(default_factory=dict)
    error_code: str | None = None
    output_accepted: bool | None = None


class BudgetEvaluation(Contract):
    places: list[EvaluatedPlace]
    recommendation_report: RecommendationReport | None
    trip_budget: TripBudget
    metadata_version: str
    llm_calls: dict[str, Count]
    llm_attempts: list[LLMAttempt] = Field(default_factory=list)
    must_visit_place_ids: list[str] = Field(default_factory=list)
    unresolved_must_visit: list[str] = Field(default_factory=list)
    must_visit_resolutions: dict[str, str | None] = Field(default_factory=dict)
    diagnostics: list[BudgetDiagnostic] = Field(default_factory=list)
    required_cost: RequiredCostAssessment | None = None
    price_limit_results: dict[str, dict[str, PriceLimitStatus]] = Field(
        default_factory=dict, exclude_if=lambda value: not value)
    supply_gaps: list[SupplyGap] = Field(default_factory=list, exclude_if=lambda value: not value)

    @model_validator(mode="after")
    def active_candidate_keys(self):
        places = {item.place_id for item in self.places}
        if len(places) != len(self.places) or any(item.place_id != item.candidate.place_id for item in self.places):
            raise ValueError("Evaluation must contain one row per active candidate")
        if (not set(self.must_visit_place_ids) <= places or
                set(self.must_visit_resolutions.values()) - {None} - places or
                any(not matches.keys() <= places for matches in self.price_limit_results.values())):
            raise ValueError("Evaluation result points to an absent candidate")
        return self
