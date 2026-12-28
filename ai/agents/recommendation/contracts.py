"""Internal data for the recommendation pipeline."""
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictInt

from shared.contracts import HotelStayEvidence, Location, OpeningHours, VisitDuration
from shared.taxonomy import LEGACY_DINING as DINING, LEGACY_GROUPS, Taxonomy as CatalogTaxonomy


# The external Google search path also supports historical provider groups.
Taxonomy = Enum("Taxonomy", {name: name for name in (
    CatalogTaxonomy.local_food.value, LEGACY_GROUPS[0], CatalogTaxonomy.restaurant.value,
    *LEGACY_GROUPS[1:5], *(tag.value for tag in CatalogTaxonomy if tag not in {*DINING, CatalogTaxonomy.hotel}),
    *LEGACY_GROUPS[5:], CatalogTaxonomy.hotel.value,
)}, type=str)


class QueryGroup(BaseModel):
    model_config = ConfigDict(extra="forbid")
    taxonomy: Taxonomy
    priority: StrictFloat = Field(ge=0, le=1)
    origin: Literal["diversity", "default", "inferred", "explicit"]
    evidence_priorities: list[StrictFloat] = Field(min_length=1)
    queries: list[str] = Field(max_length=3)


class QueryPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    groups: list[QueryGroup] = Field(min_length=1, max_length=len(Taxonomy))


class CatalogQueryGroup(QueryGroup):
    taxonomy: CatalogTaxonomy


class CatalogQueryPlan(QueryPlan):
    groups: list[CatalogQueryGroup] = Field(min_length=1, max_length=len(CatalogTaxonomy))


class Classification(BaseModel):
    model_config = ConfigDict(extra="forbid")
    place_id: str
    estimated_duration_minutes: StrictInt = Field(gt=0, le=2147483647)
    indoor_outdoor: Literal["indoor", "outdoor", "mixed", "unknown"]
    suitable_time_slots: list[Literal["morning", "afternoon", "evening"]]
    group_suitability: list[Literal["solo", "couple", "family", "friends", "group"]]
    relevance_score: StrictFloat = Field(ge=0, le=1)
    confidence: StrictFloat = Field(ge=0, le=1)
    violated_constraints: list[str] = Field(default_factory=list)
    unverified_constraints: list[str] = Field(default_factory=list)


class Classifications(BaseModel):
    model_config = ConfigDict(extra="forbid")
    places: list[Classification]


@dataclass(frozen=True)
class GooglePlace:
    place_id: str
    name: str
    location: Location
    types: tuple[str, ...]
    primary_type: str | None
    business_status: str | None
    rating: float | None
    user_rating_count: int | None
    opening_hours: OpeningHours
    hours_known: bool
    always_open: bool
    price_level: str | None
    taxonomy_tags: tuple[str, ...] = ()
    supported_meals: tuple[str, ...] | None = None
    dish_types: tuple[str, ...] | None = None
    experience_type: str | None = None
    service_scope: str | None = None
    opening_hours_verified: bool = False
    last_verified_at: datetime | None = None
    visit_duration: VisitDuration | None = None
    google_place_id: str | None = None
    price_record_present: bool = False
    hotel_stay: HotelStayEvidence | None = None
    description: str | None = None
    semantic_relevance: float | None = None
    accessibility_notes: tuple[str, ...] = ()
    reservation_required: bool | None = None


@dataclass(frozen=True)
class Match:
    place: GooglePlace
    taxonomy: Taxonomy
    rank: int
    must_visit: str | None = None
    round_index: int = 0
