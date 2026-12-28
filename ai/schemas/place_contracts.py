"""Contracts for read-only lookups in the public place catalog."""
from datetime import date, datetime
from enum import StrEnum
from typing import Annotated, Literal
from unicodedata import category

from pydantic import Field, StrictBool, StrictFloat, StrictInt, field_validator, model_validator

from shared.contracts import Clock, Model, NonEmpty, OpeningHours, SpecialHours, VisitDuration, WeeklyHours
from shared.taxonomy import ServiceTag, Taxonomy


class PlaceDetailField(StrEnum):
    DESCRIPTION = "description"
    CLASSIFICATION = "classification"
    ADDRESS = "address"
    COORDINATES = "coordinates"
    PHOTOS = "photos"
    RATING = "rating"
    OPENING_HOURS = "opening_hours"
    VISIT_DURATION = "visit_duration"
    AMENITIES_ACTIVITIES = "amenities_activities"
    PRICE = "price"


PlaceKey = Annotated[NonEmpty, Field(max_length=256)]
DetailFields = Annotated[list[PlaceDetailField], Field(min_length=1, max_length=10)]
PlaceAnswerFocus = Annotated[NonEmpty, Field(max_length=4000)]
DEFAULT_FIELDS = list(PlaceDetailField)
CHOICE_LIMIT = 5
BATCH_LIMIT = 5
SEARCH_LIMIT = 10


class PlaceSelector(Model):
    place_id: PlaceKey | None = None
    place_name: PlaceKey | None = None
    area: PlaceKey | None = None
    reference_id: PlaceKey | None = None
    place_id_evidence: PlaceKey | None = None

    @field_validator("place_id", "place_name", "area", "reference_id", "place_id_evidence")
    @classmethod
    def no_controls(cls, value):
        if value is not None and any(category(char) == "Cc" for char in value):
            raise ValueError("Control characters are not allowed")
        return value

    @model_validator(mode="after")
    def selectors(self):
        if sum(value is not None for value in (self.place_id, self.place_name, self.reference_id)) > 1:
            raise ValueError("Use at most one of place_id, place_name and reference_id")
        if self.area is not None and self.place_name is None:
            raise ValueError("area requires place_name")
        if self.place_id_evidence is not None and self.place_id_evidence != self.place_id:
            raise ValueError("place_id_evidence must equal place_id")
        return self


class PlaceDetailsArgs(PlaceSelector):
    places: list[PlaceSelector] | None = Field(default=None, min_length=1, max_length=BATCH_LIMIT)
    fields: DetailFields | None = None
    answer_focus: PlaceAnswerFocus | None = None

    @field_validator("fields")
    @classmethod
    def distinct_fields(cls, value):
        if value and len(set(value)) != len(value):
            raise ValueError("fields must be distinct")
        return value

    @model_validator(mode="after")
    def batch_or_single(self):
        if self.places is not None and any(getattr(self, key) is not None for key in PlaceSelector.model_fields):
            raise ValueError("Use places or top-level selector fields, never both")
        return self


class PlaceIdentity(Model):
    place_id: PlaceKey
    name: NonEmpty
    area_id: str | None = None
    address: str | None = None
    external_id: str | None = None


class PlaceReference(PlaceIdentity):
    reference_id: PlaceKey
    source: Literal["catalog", "choice", "itinerary"]
    day: int | None = Field(default=None, ge=1)
    itinerary_date: date | None = None
    position: int | None = Field(default=None, ge=1)
    endpoint: Literal["start", "end"] | None = None
    activity_kind: Literal["visit", "meal", "hotel_breakfast", "check_in", "check_out"] | None = None


class CostPlaceFact(Model):
    reference: PlaceReference
    nights: int | None = Field(default=None, ge=1)
    meals: int | None = Field(default=None, ge=1)


class WebPriceSource(Model):
    title: str | None = None
    url: NonEmpty
    excerpt: NonEmpty


class WebPriceEvidence(Model):
    """Web excerpts about a place missing from the catalog. Unverified and never part of a catalog total."""
    place_name: PlaceKey
    area: PlaceKey | None = None
    query: NonEmpty
    retrieved_at: datetime
    sources: list[WebPriceSource] = Field(min_length=1)


class CostContext(Model):
    """Facts of the latest cost estimate. They never update TripRequest."""
    places: list[CostPlaceFact] = Field(default_factory=list, max_length=BATCH_LIMIT)
    nights: int | None = Field(default=None, ge=1)  # Shared by all requested places, even unresolved ones.
    meals: int | None = Field(default=None, ge=1)
    meal_area: str | None = None
    meals_per_day: int | None = Field(default=None, ge=1)
    days: int | None = Field(default=None, ge=1)
    party_size: int | None = Field(default=None, ge=1)
    adults: int | None = Field(default=None, ge=0)
    children: int | None = Field(default=None, ge=0)
    children_ages: list[int] = Field(default_factory=list)
    room_count: int | None = Field(default=None, ge=1)
    visit_date: date | None = None
    # Kept so a follow-up about the same place does not search the web again.
    web_prices: list[WebPriceEvidence] = Field(default_factory=list, max_length=BATCH_LIMIT)
    # A later trip edit is newer than these facts, so counts expire with it.
    trip_facts: str
    pending: Literal["input", "choice", "web_search"] | None = None


SearchCategory = StrEnum("SearchCategory", {tag.value: tag.value for tag in (*Taxonomy, *ServiceTag)})
SearchPrice = Annotated[StrictInt, Field(ge=0)]


ALL_INTERESTS = "all"
INTEREST_LIMIT = 15


class InterestOption(Model):
    """A saved preference the user can pick. Categories are empty when no catalog mapping exists."""
    id: PlaceKey
    label: NonEmpty
    categories: list[SearchCategory] = Field(default_factory=list)


class SearchCriteria(Model):
    """Catalog filters. Every set field is a hard condition except semantic_query, which ranks."""
    area: PlaceKey | None = Field(default=None, description="City name only. Districts and streets go to name_query.")
    categories: list[SearchCategory] | None = Field(default=None, min_length=1, max_length=len(SearchCategory))
    name_query: PlaceKey | None = Field(default=None, description="Exact phrase in the name or address.")
    semantic_query: Annotated[NonEmpty, Field(max_length=300)] | None = Field(
        default=None, description="Qualities that no other argument can express, such as a beautiful view.")
    keywords: list[Annotated[NonEmpty, Field(max_length=40)]] | None = Field(
        default=None, min_length=1, max_length=10,
        description="Short phrases that descriptions with the semantic_query quality would contain, with synonyms.")
    min_price_vnd: SearchPrice | None = None
    max_price_vnd: SearchPrice | None = None
    max_price_exclusive: StrictBool | None = Field(
        default=None, description="True for under/below the amount, false for at most the amount.")
    min_rating: Annotated[float, Field(ge=0, le=5)] | None = None
    radius_km: Annotated[float, Field(gt=0, le=30)] | None = None
    open_now: StrictBool | None = None
    open_on: date | None = None
    open_time: Clock | None = None
    use_preferences: StrictBool | None = None
    interest_ids: list[PlaceKey] | None = Field(
        default=None, min_length=1, max_length=INTEREST_LIMIT,
        description='Saved interests the user picked: ids from search_context.interest_options, or only "all".')
    sort_by: Literal["price", "rating", "distance"] | None = None
    limit: Annotated[StrictInt, Field(ge=1, le=SEARCH_LIMIT)] | None = None

    @model_validator(mode="after")
    def price_bounds(self):
        if self.min_price_vnd is not None and self.max_price_vnd is not None and self.min_price_vnd > self.max_price_vnd:
            raise ValueError("min_price_vnd must not exceed max_price_vnd")
        return self

    @model_validator(mode="after")
    def interest_selection(self):
        if self.interest_ids is None:
            return self
        if self.use_preferences is False:
            raise ValueError("interest_ids contradicts use_preferences=false")
        if len(set(self.interest_ids)) != len(self.interest_ids):
            raise ValueError("interest_ids must be unique")
        if ALL_INTERESTS in self.interest_ids and len(self.interest_ids) > 1:
            raise ValueError("all cannot be combined with other interest_ids")
        return self


class SearchAnchor(Model):
    reference: PlaceReference
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)


class SearchContext(Model):
    """The latest search in a conversation, so a follow-up can refine it without repeats."""
    criteria: SearchCriteria
    anchor: SearchAnchor | None = None
    shown_ids: list[PlaceKey] = Field(default_factory=list)
    results: list[PlaceReference] = Field(default_factory=list, max_length=SEARCH_LIMIT)
    has_more: StrictBool = False
    interest_options: list[InterestOption] = Field(default_factory=list, max_length=INTEREST_LIMIT)
    pending: Literal["interests"] | None = None


class PlaceTurnState(Model):
    recent: PlaceReference | None = None
    recent_places: list[PlaceReference] = Field(default_factory=list, max_length=BATCH_LIMIT)
    choices: list[PlaceReference] = Field(default_factory=list, max_length=BATCH_LIMIT * CHOICE_LIMIT)
    fields: DetailFields | None = None
    cost: CostContext | None = Field(default=None, exclude_if=lambda value: value is None)
    search: SearchContext | None = Field(default=None, exclude_if=lambda value: value is None)


class PlaceReceipt(PlaceTurnState):
    version: Literal[1] = 1
    conversation_id: str
    revision: int
    assistant_message_id: str


class PlacePhoto(Model):
    photo_reference: str | None = None
    url: str | None = None
    width: int | None = Field(default=None, ge=0)
    height: int | None = Field(default=None, ge=0)
    attributions: list[str] | None = None


class PlaceAmount(Model):
    min: StrictInt | StrictFloat | None
    max: StrictInt | StrictFloat | None
    currency: str | None

    @model_validator(mode="after")
    def bounds(self):
        if any(value is not None and value < 0 for value in (self.min, self.max)):
            raise ValueError("Prices cannot be negative")
        if self.min is not None and self.max is not None and self.min > self.max:
            raise ValueError("Price minimum must not exceed maximum")
        return self


class PlacePrice(PlaceAmount):
    unit: str | None = None
    source_status: str | None = None
    source_urls: list[str] | None = None
    conditions: str | None = None
    requires_conditions: StrictBool | None = None
    service_scope: str | None = None
    snapshot_as_of: str | None = None
    evidence_type: str | None = None
    confidence: str | None = None
    reason: str | None = None
    original_amount: PlaceAmount | None = None

    @model_validator(mode="after")
    def unknown_bounds(self):
        if self.source_status == "UNKNOWN" and (self.min is not None or self.max is not None):
            raise ValueError("UNKNOWN price requires null bounds")
        if self.source_status in {"VERIFIED_FREE", "ESTIMATED_FREE"} and (self.min, self.max) != (0, 0):
            raise ValueError("Free price requires zero bounds")
        return self


class CatalogOpeningHours(OpeningHours):
    """The public catalog can have one schedule and no timezone or exceptions."""
    timezone: str | None = None
    weekly_schedule: list[WeeklyHours] | None = None
    special_hours: list[SpecialHours] | None = None


class PlaceDetailsData(PlaceIdentity):
    catalog_source: str | None = None
    last_verified_at: datetime | None = None
    description: str | None = None
    category: str | None = None
    primary_taxonomy: str | None = None
    types: list[str] | None = None
    taxonomy_tags: list[str] | None = None
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    photos: list[PlacePhoto] | None = None
    rating: float | None = Field(default=None, ge=0, le=5)
    rating_count: StrictInt | None = Field(default=None, ge=0)
    opening_hours: CatalogOpeningHours | None = None
    opening_hours_timezone: str | None = None
    opening_hours_verified: StrictBool | None = None
    business_status: str | None = None
    visit_duration: VisitDuration | None = None
    reservation_required: StrictBool | None = None
    accessibility_notes: list[str] | None = None
    amenities: list[str] | None = None
    activities: list[str] | None = None
    breakfast: str | None = None
    breakfast_source: str | None = None
    price: PlacePrice | None = None


class PlaceBindingError(Model):
    code: Literal["INVALID_PLACE_BINDING"] = "INVALID_PLACE_BINDING"
    field: Literal["place_id", "reference_id"]
    valid_reference_ids: list[str] = Field(default_factory=list)
    request_index: int | None = Field(default=None, ge=1, le=BATCH_LIMIT)


class PlaceWarning(Model):
    field: PlaceDetailField
    code: Literal["INVALID_STORED_FIELD", "INVALID_STORED_PRICE", "PLANNING_DEFAULT", "TRUNCATED"]


class PlaceDetailsResult(Model):
    status: Literal["FOUND", "NEEDS_INPUT", "NEEDS_CHOICE", "NOT_FOUND", "FAILED"]
    requested_fields: DetailFields | None = None
    answer_focus: PlaceAnswerFocus | None = None
    place: PlaceDetailsData | None = None
    missing_fields: list[PlaceDetailField] = Field(default_factory=list)
    warnings: list[PlaceWarning] = Field(default_factory=list)
    choices: list[PlaceReference] = Field(default_factory=list, max_length=CHOICE_LIMIT)
    has_more: StrictBool = False
    reason: Literal["PLACE_NAME_REQUIRED", "AREA_REQUIRED", "REFERENCE_REQUIRED", "VIRTUAL_PLACE"] | None = None
    error_code: Literal["PLACE_NOT_FOUND", "CATALOG_UNAVAILABLE", "INVALID_STORED_PLACE",
                        "INVALID_PLACE_BINDING"] | None = None
    retryable: StrictBool = False
    validation_error: PlaceBindingError | None = None

    @model_validator(mode="after")
    def consistent_payload(self):
        if (self.status == "FOUND") != (self.place is not None):
            raise ValueError("Only FOUND requires place data")
        if self.answer_focus is not None and self.status != "FOUND":
            raise ValueError("Only FOUND can carry an answer focus")
        if (self.status == "NEEDS_CHOICE") != bool(self.choices) or (self.has_more and not self.choices):
            raise ValueError("Only NEEDS_CHOICE requires choices")
        if (self.status in {"FOUND", "NEEDS_CHOICE", "NEEDS_INPUT"}) != (self.requested_fields is not None):
            raise ValueError("Unexpected requested_fields for status")
        if (self.status == "NEEDS_INPUT") != (self.reason in {
                "PLACE_NAME_REQUIRED", "AREA_REQUIRED", "REFERENCE_REQUIRED"}):
            raise ValueError("NEEDS_INPUT requires a clarification reason")
        if self.reason == "VIRTUAL_PLACE" and self.status != "NOT_FOUND":
            raise ValueError("Virtual places have no catalog record")
        codes = {"NOT_FOUND": {"PLACE_NOT_FOUND"},
                 "FAILED": {"CATALOG_UNAVAILABLE", "INVALID_STORED_PLACE", "INVALID_PLACE_BINDING"}}
        if self.error_code not in codes.get(self.status, {None}):
            raise ValueError("Unexpected error code for status")
        if (self.error_code == "INVALID_PLACE_BINDING") != (self.validation_error is not None):
            raise ValueError("Binding errors require structured details")
        if self.retryable and self.status != "FAILED":
            raise ValueError("Only failures can be retried")
        if self.status != "FOUND" and (self.missing_fields or self.warnings):
            raise ValueError("Only FOUND has field availability")
        fields = self.requested_fields or []
        if (len(set(fields)) != len(fields) or len(set(self.missing_fields)) != len(self.missing_fields)
                or not set(self.missing_fields).issubset(fields)
                or any(warning.field not in fields for warning in self.warnings)):
            raise ValueError("Field availability must match the requested groups")
        return self


class PlaceBatchItem(Model):
    request_index: int = Field(ge=1, le=BATCH_LIMIT)
    label: str | None = None
    result: PlaceDetailsResult


class PlaceBatchResult(Model):
    status: Literal["BATCH"] = "BATCH"
    items: list[PlaceBatchItem] = Field(min_length=1, max_length=BATCH_LIMIT)
    answer_focus: PlaceAnswerFocus | None = None


PlaceLookupResult = PlaceDetailsResult | PlaceBatchResult


class PlaceResolution(Model):
    place_id: PlaceKey | None = None
    result: PlaceDetailsResult | None = None

    @model_validator(mode="after")
    def single_outcome(self):
        if (self.place_id is None) == (self.result is None) or (self.result and self.result.status == "FOUND"):
            raise ValueError("Expected a resolved ID or an unresolved outcome")
        return self
