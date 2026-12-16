"""Standalone contracts for evaluating Agent B candidates."""
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator

from shared.contracts import (
    Contract, CostRange, DestinationResult, PlaceCandidate, RecommendationReport, TimeConstraints, TripRequest,
)


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Group(StrEnum):
    FOOD = "FOOD"
    ACCOMMODATION = "ACCOMMODATION"
    SIGHTSEEING = "SIGHTSEEING"
    TRANSPORT = "TRANSPORT"


class Priority(StrEnum):
    VERY_HIGH = "VERY_HIGH"
    HIGH = "HIGH"
    NORMAL = "NORMAL"
    LOW = "LOW"
    VERY_LOW = "VERY_LOW"


class Unit(StrEnum):
    MEAL = "VND_PER_PERSON_MEAL"
    VISIT = "VND_PER_PERSON_VISIT"
    NIGHT = "VND_PER_PERSON_NIGHT"


class PriceStatus(StrEnum):
    VERIFIED_FREE = "VERIFIED_FREE"
    VERIFIED = "VERIFIED"
    ESTIMATED = "ESTIMATED"
    UNVERIFIED = "UNVERIFIED"
    UNKNOWN = "UNKNOWN"


Count = Annotated[StrictInt, Field(ge=0)]
PositiveCount = Annotated[StrictInt, Field(gt=0)]
Confidence = Annotated[float, Field(ge=0, le=1)]
PriceAmount = Annotated[StrictInt, Field(ge=0, le=2**63 - 1)]


class ConfirmedPass(CostRange):
    """Confirmed per-person fare for one purchase, covering these places."""
    product_key: str = Field(min_length=1)
    covered_place_ids: list[str] = Field(min_length=1)
    source: str = Field(min_length=1)


class PriceSelection(Model):
    """Optional confirmed booking details absent from current Agent A/B contracts."""
    service_scope: str | None = None
    rate_index: Count | None = None
    conditions_confirmed: bool = False
    calculation_inputs: dict[str, str | int | bool] = Field(default_factory=dict)
    pass_purchase: ConfirmedPass | None = None
    outside_standard_scope: bool = False


class BudgetInput(Model):
    request: TripRequest
    destination: DestinationResult
    time_constraints: TimeConstraints
    places: list[PlaceCandidate]
    recommendation_report: RecommendationReport | None = None
    must_visit_place_ids: list[str] = Field(default_factory=list)
    price_selections: dict[str, PriceSelection] = Field(default_factory=dict)
    accommodation_nights: Count | None = None

    @model_validator(mode="after")
    def contract_matches(self):
        ids = {p.place_id for p in self.places}
        if len(ids) != len(self.places) or not self.price_selections.keys() <= ids:
            raise ValueError("Duplicate place or selection for an absent place")
        days = self.time_constraints.days
        trip = self.request.trip
        if ((trip.start_date and trip.start_date != days[0].date)
                or (trip.end_date and trip.end_date != days[-1].date)
                or (trip.duration_days and trip.duration_days != len(days))
                or (self.accommodation_nights is not None and self.accommodation_nights >= len(days))):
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


class Price(Model):
    price_min: int | float | None = None
    price_max: int | float | None = None
    price_unit: Unit | None = None
    price_status: PriceStatus = PriceStatus.UNKNOWN
    confidence: Confidence = 0
    source_urls: list[str] = Field(default_factory=list)
    conditions: list[str] = Field(default_factory=list)
    shared_product_key: str | None = None
    shared_cost_key: str | None = None
    booking_total_vnd: int | None = None
    price_estimation_evidence: PriceEstimate | None = None
    warnings: list[str] = Field(default_factory=list)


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
    currency: Literal["VND"] = "VND"
    party_size: Count | None
    amount_basis: Literal["GROUP", "PERSON"]
    total_per_person: Count | None
    included_groups: list[Group]
    group_budgets: dict[Group, Count]
    unallocated_per_person: Count | None
    transport_reserve_per_person: Count
    accommodation_nights: Count
    demand_counts: dict[str, Count]
    known_must_visit_min_per_person: int | float
    preference: PreferenceAnalysis
    spending_strategy: SpendingStrategy
    references: list[BudgetRole]
    warnings: list[str]


class BudgetEvaluation(Contract):
    places: list[EvaluatedPlace]
    recommendation_report: RecommendationReport | None
    trip_budget: TripBudget
    metadata_version: str
    llm_calls: dict[str, Count]
