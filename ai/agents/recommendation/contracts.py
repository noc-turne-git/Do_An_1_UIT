"""Internal data for the recommendation pipeline."""
from dataclasses import dataclass
from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictInt

from shared.contracts import HotelStayEvidence, Location, OpeningHours, VisitDuration


class Taxonomy(str, Enum):
    local_food = "local_food"
    seafood_dining = "seafood_dining"
    restaurant = "restaurant"
    street_food = "street_food"
    cafe = "cafe"
    scenic_cafe = "scenic_cafe"
    wellness_spa = "wellness_spa"
    beach = "beach"
    nature_scenery = "nature_scenery"
    island_boat_tour = "island_boat_tour"
    culture_history = "culture_history"
    temple_religious = "temple_religious"
    museum = "museum"
    shopping_market = "shopping_market"
    theme_park_entertainment = "theme_park_entertainment"
    nightlife = "nightlife"
    photo_spot = "photo_spot"
    adventure_sport = "adventure_sport"
    hotel = "hotel"


DINING = frozenset(list(Taxonomy)[:4])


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
