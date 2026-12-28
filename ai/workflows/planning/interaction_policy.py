"""Deterministic selection over checkpoint state and validated interaction evidence."""
from datetime import date as LocalDate
from typing import Literal
from uuid import UUID

from pydantic import Field

from ai.agents.budget.contracts import RequiredCostAssessment
from ai.schemas.interaction_contracts import (
    RecommendationCode, RecommendationIssue, RouteAction, RouteDecision, RouteReason, SearchTarget,
)
from shared.contracts import ArtifactReferences, Minutes, Model, NonEmpty, PositiveInt

Action = RouteAction
Reason = RouteReason

_ACTION_PRIORITY = {
    Reason.SCOPE_REVALIDATION: 2,
    Reason.SCOPE_APPROVAL: 2,
    Reason.REQUIRED_COST_CONFLICT: 3,
    Reason.MUST_VISIT_RESOLUTION: 4,
    Reason.REQUIRED_PRICE_FACTS: 5,
    Reason.COVERAGE: 6,
    Reason.PRICED_ALTERNATIVE: 7,
    Reason.REQUIRED_COST_UNCERTAIN: 8,
    Reason.OPTIONAL_REFERENCE: 9,
    Reason.SUPPLY_GAP: 9,
    Reason.REQUIRED_AVAILABILITY: 10,
}


class QuestionOpportunity(Model):
    basis: NonEmpty
    reason: Literal[
        RouteReason.SCOPE_APPROVAL, RouteReason.REQUIRED_COST_CONFLICT,
        RouteReason.MUST_VISIT_RESOLUTION, RouteReason.REQUIRED_PRICE_FACTS,
        RouteReason.PRICED_ALTERNATIVE, RouteReason.REQUIRED_COST_UNCERTAIN,
        RouteReason.REQUIRED_AVAILABILITY,
    ]
    required: bool
    date: LocalDate | None = None
    start_minutes: Minutes | None = None
    group: str = ""
    role: str = ""


class SearchOpportunity(Model):
    work_key: NonEmpty
    reason: Literal[
        RouteReason.MUST_VISIT_RESOLUTION, RouteReason.REQUIRED_PRICE_FACTS,
        RouteReason.COVERAGE, RouteReason.PRICED_ALTERNATIVE, RouteReason.OPTIONAL_REFERENCE,
        RouteReason.SUPPLY_GAP,
    ]
    target: SearchTarget
    supported: bool


class PolicyInput(Model):
    input_revision: Minutes
    dependency_refs: ArtifactReferences
    observed_revision: Minutes | None = None
    technical_failure: bool = False
    open_question_id: UUID | None = None
    pending_operation_id: UUID | None = None
    checkpoint_requested: bool = False
    blocked_upstream: bool = False
    scope_revalidation_available: bool = False
    recommendation_issues: list[RecommendationIssue] = Field(default_factory=list)
    required_cost: RequiredCostAssessment | None = None
    budget_conflict_retained: bool = False
    questions: list[QuestionOpportunity] = Field(default_factory=list)
    closed_question_bases: set[str] = Field(default_factory=set)
    search: list[SearchOpportunity] = Field(default_factory=list)
    closed_work_keys: set[str] = Field(default_factory=set)
    max_targets: PositiveInt = 3
    questions_remaining: Minutes = 0
    batches_remaining: Minutes = 0
    optional_batches_remaining: Minutes = 0
    search_stop: Literal[
        RouteReason.QUOTA_EXHAUSTED, RouteReason.NO_PROGRESS, RouteReason.UNSUPPORTED,
    ] | None = None


def _question_order(item):
    return (_ACTION_PRIORITY[item.reason], not item.required, item.date or LocalDate.max,
            item.start_minutes if item.start_minutes is not None else 1440,
            item.group, item.role, item.basis)


def _search_order(item):
    target = item.target
    return (_ACTION_PRIORITY[item.reason], not target.required, target.date or LocalDate.max,
            target.window_minutes[0] if target.window_minutes is not None else 1440,
            target.group or "", target.role, target.target_id)


def confirmed_overrun(assessment):
    return (
        assessment is not None
        and assessment.status == "ABOVE_ALLOWED_BUDGET"
        and assessment.allowed_vnd is not None
        and assessment.confirmed_min_vnd > assessment.allowed_vnd
    )


def select_route(state: PolicyInput) -> RouteDecision:
    refs = state.dependency_refs

    def decision(action, reason, **evidence):
        return RouteDecision(input_revision=state.input_revision, dependency_refs=refs,
                             action=action, reason_code=reason, **evidence)

    if state.observed_revision is not None and state.observed_revision != state.input_revision:
        return decision(Action.STOP, Reason.STALE_REVISION)
    if state.pending_operation_id is not None:
        return decision(Action.PAUSE_BLOCKED, Reason.WAITING_RECONCILIATION,
                        operation_id=state.pending_operation_id)
    if state.technical_failure:
        return decision(Action.PAUSE_BLOCKED, Reason.TECHNICAL_FAILURE)
    if state.open_question_id is not None:
        return decision(Action.STOP, Reason.WAITING_USER, question_id=state.open_question_id)
    if state.checkpoint_requested:
        return decision(Action.STOP, Reason.REQUESTED_CHECKPOINT)
    if state.blocked_upstream:
        return decision(Action.PAUSE_BLOCKED, Reason.UPSTREAM_BLOCKED)
    if refs.destination_result_id is None:
        return decision(Action.RUN_A, Reason.DESTINATION_REQUIRED)
    if refs.time_constraints_id is None:
        return decision(Action.RUN_CONSTRAINTS, Reason.CONSTRAINTS_REQUIRED)
    if refs.candidates_id is None:
        return decision(Action.RUN_B, Reason.INITIAL_RECOMMENDATION)

    issues = {item.code for item in state.recommendation_issues}
    if state.scope_revalidation_available and RecommendationCode.SCOPE_METADATA_INVALID in issues:
        return decision(Action.RUN_A, Reason.SCOPE_REVALIDATION)
    overrun = confirmed_overrun(state.required_cost)
    questions = sorted(
        (item for item in state.questions if state.questions_remaining
         and item.basis not in state.closed_question_bases
         and (item.reason != Reason.REQUIRED_COST_CONFLICT
              or (overrun and not state.budget_conflict_retained))),
        key=_question_order,
    )
    search = sorted(
        (item for item in state.search if state.batches_remaining and item.supported
         and item.work_key not in state.closed_work_keys
         and (item.reason != Reason.SUPPLY_GAP or not overrun)
         and (item.reason != Reason.OPTIONAL_REFERENCE or (
             state.optional_batches_remaining and not (overrun and state.budget_conflict_retained)))),
        key=_search_order,
    )
    # When scope changes require approval, no downstream query can assume approval.
    scope_question = next((item for item in questions if item.reason == Reason.SCOPE_APPROVAL), None)
    if scope_question:
        return decision(Action.ASK_USER, scope_question.reason, diagnostic_keys=[scope_question.basis])
    scope_issues = {RecommendationCode.SCOPE_METADATA_INVALID, RecommendationCode.SCOPE_EXTENSION_REQUIRED}
    if issues & scope_issues:
        return decision(Action.PAUSE_BLOCKED, Reason.UPSTREAM_BLOCKED)

    if refs.costed_candidates_id is None:
        conflict = next((item for item in questions if item.reason == Reason.MUST_VISIT_RESOLUTION), None)
        if conflict and RecommendationCode.MUST_VISIT_AVOID_CONFLICT in issues:
            return decision(Action.ASK_USER, conflict.reason, diagnostic_keys=[conflict.basis])
        search = [item for item in search if RecommendationCode.EMPTY_POOL in issues
                  and item.reason == Reason.COVERAGE]
        questions = []
        if not search:
            return decision(Action.RUN_C, Reason.BUDGET_EVALUATION)

    first_question = questions[0] if questions else None
    first_search = search[0] if search else None
    if first_question and (
        first_search is None or _ACTION_PRIORITY[first_question.reason] < _ACTION_PRIORITY[first_search.reason]
        or first_question.reason == first_search.reason == Reason.REQUIRED_PRICE_FACTS
    ):
        return decision(Action.ASK_USER, first_question.reason, diagnostic_keys=[first_question.basis])
    if first_search:
        # A batch may include other targets at the same priority using the same approval scope.
        batch = [item.target for item in search if item.reason == first_search.reason
                 and item.target.area == first_search.target.area][:state.max_targets]
        return decision(Action.SEARCH_B, first_search.reason, target_ids=[target.target_id for target in batch],
                        diagnostic_keys=sorted({key for target in batch for key in target.diagnostic_keys}))
    if refs.planning_input_id is not None:
        return decision(Action.STOP, Reason.NO_ACTION)
    if overrun:
        return decision(Action.BUILD_HANDOFF, Reason.REQUIRED_COST_CONFLICT)
    return decision(Action.BUILD_HANDOFF, state.search_stop or Reason.NO_ACTION)
