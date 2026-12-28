"""Typed messages for deterministic travel planning interactions."""
from datetime import date as LocalDate
from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, JsonValue, field_validator, model_validator

from ai.agents.budget.contracts import Group, PriceSelection, RequiredCostAssessment, Unit
from shared.contracts import (
    ArtifactReferences, CostRange, DestinationResult, Minutes, Model, Money, NonEmpty,
    PlaceCandidate, PositiveInt, RecommendationReport, Region, TimeConstraints,
    TripRequest,
)


class RecommendationCode(StrEnum):
    EMPTY_POOL = "EMPTY_POOL"
    TAXONOMY_SHORTAGE = "TAXONOMY_SHORTAGE"
    SCOPE_METADATA_INVALID = "SCOPE_METADATA_INVALID"
    SCOPE_EXTENSION_REQUIRED = "SCOPE_EXTENSION_REQUIRED"
    UNRESOLVED_MUST_VISIT = "UNRESOLVED_MUST_VISIT"
    BLOCKED_MUST_VISIT = "BLOCKED_MUST_VISIT"
    MUST_VISIT_AVOID_CONFLICT = "MUST_VISIT_AVOID_CONFLICT"
    PROVIDER_QUOTA = "PROVIDER_QUOTA"


class ReferenceEvidence(Model):
    kind: Literal["reference"] = "reference"
    reference: NonEmpty
    match_ids: list[NonEmpty] = Field(default_factory=list)
    avoid_references: list[NonEmpty] = Field(default_factory=list)


class ScopeEvidence(Model):
    kind: Literal["scope"] = "scope"
    current_area_id: NonEmpty | None = None
    proposed_area_ids: list[NonEmpty] = Field(default_factory=list)


class SearchUsage(Model):
    provider_attempts: Minutes = 0
    catalog_queries: Minutes = 0
    llm_attempts: Minutes = 0


class ProviderUsageEvidence(Model):
    kind: Literal["provider"] = "provider"
    provider: NonEmpty
    usage: SearchUsage


class PoolEvidence(Model):
    kind: Literal["pool"] = "pool"
    candidate_count: Minutes
    group_or_taxonomy: NonEmpty | None = None


class RecommendationIssue(Model):
    code: RecommendationCode
    reference: NonEmpty | None = None
    area_id: NonEmpty | None = None
    group_or_taxonomy: NonEmpty | None = None
    place_ids: list[NonEmpty] = Field(default_factory=list)
    evidence: Annotated[
        ReferenceEvidence | ScopeEvidence | ProviderUsageEvidence | PoolEvidence,
        Field(discriminator="kind"),
    ]

    @model_validator(mode="after")
    def evidence_matches_code(self):
        if self.code in {RecommendationCode.EMPTY_POOL, RecommendationCode.TAXONOMY_SHORTAGE}:
            kind = PoolEvidence
        elif self.code in {RecommendationCode.SCOPE_METADATA_INVALID, RecommendationCode.SCOPE_EXTENSION_REQUIRED}:
            kind = ScopeEvidence
        elif self.code == RecommendationCode.PROVIDER_QUOTA:
            kind = ProviderUsageEvidence
        else:
            kind = ReferenceEvidence
        if not isinstance(self.evidence, kind):
            raise ValueError("recommendation issue code and evidence kind disagree")
        return self


class InitialRecommendationResult(Model):
    places: list[PlaceCandidate]
    report: RecommendationReport | None = None
    issues: list[RecommendationIssue] = Field(default_factory=list)

    @model_validator(mode="after")
    def unique_candidates(self):
        if len({place.place_id for place in self.places}) != len(self.places):
            raise ValueError("candidate IDs must be unique")
        return self


class SearchArea(Model):
    destination_artifact_id: UUID
    area_id: NonEmpty
    region: Region
    timezone: NonEmpty
    approved_subarea_ids: list[NonEmpty] = Field(default_factory=list)

    @field_validator("timezone")
    @classmethod
    def known_timezone(cls, value):
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("expected an IANA timezone") from exc
        return value


class SearchPurpose(StrEnum):
    COVERAGE = "COVERAGE"
    PRICED_ALTERNATIVE = "PRICED_ALTERNATIVE"
    WITHIN_REFERENCE = "WITHIN_REFERENCE"
    RESOLVE_MUST_VISIT = "RESOLVE_MUST_VISIT"
    RECHECK_SAME_PLACE = "RECHECK_SAME_PLACE"
    SUPPLY_GAP = "SUPPLY_GAP"


class SearchTarget(Model):
    target_id: NonEmpty
    purpose: SearchPurpose
    group: Group | None = None
    role: NonEmpty
    date: LocalDate | None = None
    window_minutes: tuple[Minutes, Minutes] | None = None
    requested_count: PositiveInt
    reference_vnd: Money | None = None
    comparison_unit: Unit | None = None
    # Only for SUPPLY_GAP: the comparable price a new candidate needs to help reach the spending target.
    price_range_vnd: CostRange | None = Field(default=None, exclude_if=lambda value: value is None)
    area: SearchArea
    excluded_place_ids: list[NonEmpty] = Field(default_factory=list)
    must_visit_reference: NonEmpty | None = None
    same_place_id: NonEmpty | None = None
    diagnostic_keys: list[NonEmpty] = Field(default_factory=list)
    required: bool

    @property
    def solver_shortage(self):
        return any(code in {"meal_provider_missing", "candidate_shortage", "hotel_unavailable",
                            "interest_provider_missing"}
                   for code in self.diagnostic_keys)

    @model_validator(mode="after")
    def valid_basis(self):
        if self.window_minutes is not None:
            start, end = self.window_minutes
            if self.date is None or not 0 <= start < end <= 1440:
                raise ValueError("search window requires a local date and valid minute bounds")
        if self.price_range_vnd is not None and (
                self.purpose != SearchPurpose.SUPPLY_GAP or self.reference_vnd is not None):
            raise ValueError("a price range belongs to a supply gap without a reference amount")
        if (self.reference_vnd is None and self.price_range_vnd is None) != (self.comparison_unit is None):
            raise ValueError("reference amount and comparison unit must be supplied together")
        if self.purpose == SearchPurpose.RECHECK_SAME_PLACE and self.same_place_id is None:
            raise ValueError("recheck requires a canonical place ID")
        if self.purpose == SearchPurpose.RESOLVE_MUST_VISIT and self.must_visit_reference is None:
            raise ValueError("identity lookup requires a must-visit reference")
        return self


class SearchAllowance(Model):
    max_new_candidates: PositiveInt
    provider_attempts_remaining: Minutes
    catalog_queries_remaining: Minutes
    llm_attempts_remaining: Minutes


class SupplementalSearchRequest(Model):
    operation_id: UUID
    workflow_id: UUID
    input_revision: Minutes
    pool_artifact_id: UUID
    time_constraints_artifact_id: UUID
    request: TripRequest
    destination: DestinationResult
    time_constraints: TimeConstraints
    targets: list[SearchTarget] = Field(min_length=1)
    quota: SearchAllowance
    trip_id: UUID | None = None
    provider_trip_limit: PositiveInt | None = None
    # Popularity scale of the active pool, so that new candidates score on the same basis.
    popularity_cap: float | None = Field(default=None, gt=0, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def compatible_targets(self):
        from ai.planning.scheduling_policy import day_bounds

        if len({target.target_id for target in self.targets}) != len(self.targets):
            raise ValueError("target IDs must be unique")
        days = {day.date: day for day in self.time_constraints.days}
        for target in self.targets:
            if target.area.region != self.destination.selected_region:
                raise ValueError("target belongs to a different destination")
            if target.date is None:
                continue
            day = days.get(target.date)
            if day is None:
                raise ValueError("search target is outside trip dates")
            if target.window_minutes is not None:
                start, end = target.window_minutes
                left, right = day_bounds(day)
                if max(start, left) >= min(end, right):
                    raise ValueError("search target does not overlap the activity window")
        return self


class OutcomeStatus(StrEnum):
    FOUND = "FOUND"
    PARTIAL = "PARTIAL"
    NO_MATCH = "NO_MATCH"
    UNSUPPORTED = "UNSUPPORTED"
    QUOTA_EXHAUSTED = "QUOTA_EXHAUSTED"


class TargetOutcome(Model):
    target_id: NonEmpty
    status: OutcomeStatus
    place_ids: list[NonEmpty] = Field(default_factory=list)
    reason_code: Literal[
        "NO_ELIGIBLE_MATCH", "NO_PRICE_HINT", "UNSUPPORTED_ROLE",
        "UNSUPPORTED_AREA", "PROVIDER_CAP", "CATALOG_CAP", "CLASSIFIER_CAP",
    ] | None = None
    price_evidence: dict[NonEmpty, Literal["CATALOG_RECORD_PRESENT", "NOT_OBSERVED"]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def consistent_evidence(self):
        ids = set(self.place_ids)
        if len(ids) != len(self.place_ids) or not self.price_evidence.keys() <= ids:
            raise ValueError("outcome evidence must reference unique returned candidates")
        if bool(ids) != (self.status in {OutcomeStatus.FOUND, OutcomeStatus.PARTIAL}):
            raise ValueError("outcome status and matches disagree")
        return self


class SupplementalSearchResult(Model):
    operation_id: UUID
    input_revision: Minutes
    pool_artifact_id: UUID
    candidates: list[PlaceCandidate]
    outcomes: list[TargetOutcome]
    usage: SearchUsage

    @model_validator(mode="after")
    def consistent_matches(self):
        ids = {candidate.place_id for candidate in self.candidates}
        if len(ids) != len(self.candidates) or len({o.target_id for o in self.outcomes}) != len(self.outcomes):
            raise ValueError("candidate and outcome IDs must be unique")
        if ids != {place_id for outcome in self.outcomes for place_id in outcome.place_ids}:
            raise ValueError("outcomes and candidate pool disagree")
        return self

    def validate_for(self, batch: SupplementalSearchRequest):
        if (self.operation_id, self.input_revision, self.pool_artifact_id) != (
            batch.operation_id, batch.input_revision, batch.pool_artifact_id,
        ):
            raise ValueError("result belongs to a different operation or pool")
        targets = {target.target_id: target for target in batch.targets}
        if {outcome.target_id for outcome in self.outcomes} != targets.keys():
            raise ValueError("one outcome is required for every requested target")
        quota = batch.quota
        if (
            len(self.candidates) > quota.max_new_candidates
            or self.usage.provider_attempts > quota.provider_attempts_remaining
            or self.usage.catalog_queries > quota.catalog_queries_remaining
            or self.usage.llm_attempts > quota.llm_attempts_remaining
        ):
            raise ValueError("search exceeded its allowance")
        for outcome in self.outcomes:
            target = targets[outcome.target_id]
            ids = set(outcome.place_ids)
            if ids and (outcome.status == OutcomeStatus.FOUND) != (len(ids) >= target.requested_count):
                raise ValueError("outcome does not report its fulfilled target count")
            if ids.intersection(target.excluded_place_ids):
                raise ValueError("result reintroduced excluded candidates")
            if target.same_place_id and ids - {target.same_place_id}:
                raise ValueError("recheck returned a different place")
        return self


class RouteAction(StrEnum):
    RUN_A = "RUN_A"
    RUN_CONSTRAINTS = "RUN_CONSTRAINTS"
    RUN_B = "RUN_B"
    SEARCH_B = "SEARCH_B"
    RUN_C = "RUN_C"
    ASK_USER = "ASK_USER"
    BUILD_HANDOFF = "BUILD_HANDOFF"
    PAUSE_BLOCKED = "PAUSE_BLOCKED"
    STOP = "STOP"


class RouteReason(StrEnum):
    STALE_REVISION = "STALE_REVISION"
    TECHNICAL_FAILURE = "TECHNICAL_FAILURE"
    WAITING_USER = "WAITING_USER"
    WAITING_RECONCILIATION = "WAITING_RECONCILIATION"
    DESTINATION_REQUIRED = "DESTINATION_REQUIRED"
    CONSTRAINTS_REQUIRED = "CONSTRAINTS_REQUIRED"
    UPSTREAM_BLOCKED = "UPSTREAM_BLOCKED"
    INITIAL_RECOMMENDATION = "INITIAL_RECOMMENDATION"
    SCOPE_REVALIDATION = "SCOPE_REVALIDATION"
    SCOPE_APPROVAL = "SCOPE_APPROVAL"
    REQUIRED_COST_CONFLICT = "REQUIRED_COST_CONFLICT"
    MUST_VISIT_RESOLUTION = "MUST_VISIT_RESOLUTION"
    REQUIRED_PRICE_FACTS = "REQUIRED_PRICE_FACTS"
    SHARED_PURCHASE_UNSUPPORTED = "SHARED_PURCHASE_UNSUPPORTED"
    COVERAGE = "COVERAGE"
    PRICED_ALTERNATIVE = "PRICED_ALTERNATIVE"
    BUDGET_EVALUATION = "BUDGET_EVALUATION"
    REQUIRED_COST_UNCERTAIN = "REQUIRED_COST_UNCERTAIN"
    OPTIONAL_REFERENCE = "OPTIONAL_REFERENCE"
    SUPPLY_GAP = "SUPPLY_GAP"
    REQUIRED_AVAILABILITY = "REQUIRED_AVAILABILITY"
    QUOTA_EXHAUSTED = "QUOTA_EXHAUSTED"
    NO_PROGRESS = "NO_PROGRESS"
    UNSUPPORTED = "UNSUPPORTED"
    NO_ACTION = "NO_ACTION"
    REQUESTED_CHECKPOINT = "REQUESTED_CHECKPOINT"


class RouteDecision(Model):
    input_revision: Minutes
    dependency_refs: ArtifactReferences
    action: RouteAction
    reason_code: RouteReason
    diagnostic_keys: list[NonEmpty] = Field(default_factory=list)
    target_ids: list[NonEmpty] = Field(default_factory=list)
    operation_id: UUID | None = None
    question_id: UUID | None = None

    @model_validator(mode="after")
    def action_basis(self):
        if bool(self.target_ids) != (self.action == RouteAction.SEARCH_B):
            raise ValueError("only supplemental search routes name target IDs")
        if len(set(self.target_ids)) != len(self.target_ids):
            raise ValueError("search route target IDs must be unique")
        if self.question_id is not None and self.action not in {RouteAction.STOP, RouteAction.ASK_USER}:
            raise ValueError("question identity requires a question or waiting route")
        if self.operation_id is not None and self.action not in {RouteAction.SEARCH_B, RouteAction.PAUSE_BLOCKED}:
            raise ValueError("operation identity requires search or reconciliation")
        return self


class PriceEvidence(Model):
    kind: Literal["price"] = "price"
    place_id: NonEmpty
    tariff_fingerprint: NonEmpty
    fact_keys: list[NonEmpty] = Field(min_length=1)
    service_scopes: list[NonEmpty] = Field(default_factory=list)
    rate_indexes: list[Minutes] = Field(default_factory=list)
    party_size: PositiveInt | None = None


class RequiredCostEvidence(Model):
    kind: Literal["required_cost"] = "required_cost"
    assessment: RequiredCostAssessment


class ConfirmIdentity(Model):
    kind: Literal["confirm_identity"] = "confirm_identity"
    reference: NonEmpty
    place_id: NonEmpty


class ApproveScope(Model):
    kind: Literal["approve_scope"] = "approve_scope"
    area_ids: list[NonEmpty] = Field(min_length=1)


class ConfirmPriceFacts(Model):
    kind: Literal["confirm_price_facts"] = "confirm_price_facts"
    place_id: NonEmpty
    tariff_fingerprint: NonEmpty
    selection: PriceSelection


class RequestChange(Model):
    field: NonEmpty
    previous: JsonValue
    value: JsonValue


class ConfirmRequestPatch(Model):
    kind: Literal["confirm_request_patch"] = "confirm_request_patch"
    changes: list[RequestChange] = Field(min_length=1)


class ConfirmAccommodationNights(Model):
    kind: Literal["confirm_accommodation_nights"] = "confirm_accommodation_nights"
    nights: Minutes


class Decline(Model):
    kind: Literal["decline"] = "decline"


class Unknown(Model):
    kind: Literal["unknown"] = "unknown"


InteractionAction = Annotated[
    ConfirmIdentity | ApproveScope | ConfirmPriceFacts | ConfirmRequestPatch |
    ConfirmAccommodationNights | Decline | Unknown,
    Field(discriminator="kind"),
]


class InteractionOption(Model):
    option_id: NonEmpty
    label: NonEmpty
    action: InteractionAction


class InteractionQuestion(Model):
    question_id: UUID
    input_revision: Minutes
    dependency_fingerprint: NonEmpty
    issue: Literal[
        "MUST_VISIT_IDENTITY", "MUST_VISIT_CONFLICT", "SEARCH_SCOPE",
        "PRICE_FACTS", "BUDGET_CONFLICT", "REQUIRED_AVAILABILITY",
    ]
    evidence: Annotated[
        ReferenceEvidence | ScopeEvidence | PriceEvidence | RequiredCostEvidence,
        Field(discriminator="kind"),
    ]
    fields: list[NonEmpty] = Field(min_length=1)
    options: list[InteractionOption] = Field(default_factory=list)
    current_values: dict[NonEmpty, JsonValue] = Field(default_factory=dict)

    @model_validator(mode="after")
    def unique_fields_and_options(self):
        if len(set(self.fields)) != len(self.fields):
            raise ValueError("question fields must be unique")
        if len({option.option_id for option in self.options}) != len(self.options):
            raise ValueError("interaction option IDs must be unique")
        if not self.current_values.keys() <= set(self.fields):
            raise ValueError("current values must belong to issued fields")
        evidence_types = {
            "MUST_VISIT_IDENTITY": ReferenceEvidence, "MUST_VISIT_CONFLICT": ReferenceEvidence,
            "SEARCH_SCOPE": ScopeEvidence, "PRICE_FACTS": PriceEvidence,
            "BUDGET_CONFLICT": RequiredCostEvidence, "REQUIRED_AVAILABILITY": ReferenceEvidence,
        }
        if not isinstance(self.evidence, evidence_types[self.issue]):
            raise ValueError("interaction issue and evidence kind disagree")
        for option in self.options:
            action = option.action
            evidence = self.evidence
            if isinstance(action, ConfirmIdentity) and (
                not isinstance(evidence, ReferenceEvidence) or action.reference != evidence.reference
                or action.place_id not in evidence.match_ids
            ):
                raise ValueError("identity option differs from evidence")
            if isinstance(action, ApproveScope) and (
                not isinstance(evidence, ScopeEvidence) or action.area_ids != evidence.proposed_area_ids
            ):
                raise ValueError("scope option differs from evidence")
            if isinstance(action, ConfirmPriceFacts) and (
                not isinstance(evidence, PriceEvidence) or action.place_id != evidence.place_id
                or action.tariff_fingerprint != evidence.tariff_fingerprint
            ):
                raise ValueError("price option differs from evidence")
        return self


class InteractionAnswer(Model):
    question_id: UUID
    expected_input_revision: Minutes
    action: InteractionAction
    option_id: NonEmpty | None = None

    def validate_for(self, question: InteractionQuestion):
        if self.question_id != question.question_id or self.expected_input_revision != question.input_revision:
            raise ValueError("interaction answer uses a stale question or revision")
        if self.option_id is not None:
            option = next((option for option in question.options if option.option_id == self.option_id), None)
            if option is None or self.action != option.action:
                raise ValueError("answer does not match an issued option")
        elif isinstance(self.action, (ConfirmIdentity, ApproveScope)):
            raise ValueError("identity and scope actions require an issued option")
        return self


class FactProvenance(Model):
    question_id: UUID
    answer_id: UUID
    dependency_fingerprint: NonEmpty


class ConfirmedBudgetFacts(Model):
    must_visit_place_ids: list[NonEmpty] = Field(default_factory=list)
    must_visit_resolutions: dict[NonEmpty, NonEmpty] = Field(default_factory=dict)
    accommodation_nights: Minutes | None = None
    price_selections: dict[NonEmpty, PriceSelection] = Field(default_factory=dict)
    price_tariff_fingerprints: dict[NonEmpty, NonEmpty] = Field(default_factory=dict)
    provenance: dict[NonEmpty, FactProvenance] = Field(default_factory=dict)
