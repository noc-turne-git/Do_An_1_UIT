from fractions import Fraction
from uuid import UUID

import pytest

from ai.agents.budget.contracts import RequiredCostAssessment
from ai.orchestration.interaction_contracts import RouteReason, SearchTarget
from ai.orchestration.interaction_policy import PolicyInput, QuestionOpportunity, SearchOpportunity, select_route
from shared.contracts import ArtifactReferences, Region


ID = UUID(int=1)


def state(**updates):
    return PolicyInput(**({
        "input_revision": 4,
        "dependency_refs": ArtifactReferences(destination_result_id=ID, time_constraints_id=ID,
                                               candidates_id=ID, costed_candidates_id=ID),
        "questions_remaining": 3, "batches_remaining": 2, "optional_batches_remaining": 1,
    } | updates))


def opportunity(key, reason, *, required=True, supported=True):
    return SearchOpportunity(work_key=key, reason=reason, supported=supported, target=SearchTarget(
        target_id=key, purpose="COVERAGE", role="activities", required=required, requested_count=1,
        area=dict(destination_artifact_id=ID, area_id="hue", timezone="Asia/Ho_Chi_Minh",
                  region=Region(city="Huế", province="Huế", country="Việt Nam")),
    ))


@pytest.mark.parametrize(("updates", "reason"), [
    ({"observed_revision": 3, "open_question_id": ID}, "STALE_REVISION"),
    ({"open_question_id": ID}, "WAITING_USER"),
    ({"pending_operation_id": ID}, "WAITING_RECONCILIATION"),
    ({"technical_failure": True}, "TECHNICAL_FAILURE"),
    ({"checkpoint_requested": True}, "REQUESTED_CHECKPOINT"),
    ({"blocked_upstream": True}, "UPSTREAM_BLOCKED"),
    ({"dependency_refs": ArtifactReferences()}, "DESTINATION_REQUIRED"),
    ({"dependency_refs": ArtifactReferences(destination_result_id=ID)}, "CONSTRAINTS_REQUIRED"),
    ({"dependency_refs": ArtifactReferences(destination_result_id=ID, time_constraints_id=ID)},
     "INITIAL_RECOMMENDATION"),
    ({"dependency_refs": ArtifactReferences(destination_result_id=ID, time_constraints_id=ID,
                                           candidates_id=ID)}, "BUDGET_EVALUATION"),
    ({"search_stop": "QUOTA_EXHAUSTED"}, "QUOTA_EXHAUSTED"),
    ({}, "NO_ACTION"),
])
def test_checkpoint_and_prerequisite_priority(updates, reason):
    assert select_route(state(**updates)).reason_code == reason


def assessment(allowed):
    return RequiredCostAssessment(basis="GROUP", budget_vnd=100, allowed_vnd=allowed, known_min_vnd=100,
                                  known_max_vnd=100, confirmed_min_vnd=100, unpriced_place_ids=[],
                                  status="NO_KNOWN_OVERRUN" if allowed == 100 else "ABOVE_ALLOWED_BUDGET")


def test_exact_verified_cost_preempts_reference_and_retention_closes_optional_search():
    search = [opportunity("reference", RouteReason.OPTIONAL_REFERENCE, required=False)]
    questions = [QuestionOpportunity(basis="cap", reason=RouteReason.REQUIRED_COST_CONFLICT, required=True)]
    values = dict(search=search, questions=questions, required_cost=assessment(Fraction(199, 2)))
    assert select_route(state(**values)).reason_code == "REQUIRED_COST_CONFLICT"
    assert select_route(state(**values, budget_conflict_retained=True)).action == "BUILD_HANDOFF"
    assert select_route(state(**(values | {"required_cost": assessment(Fraction(100))}))).reason_code == (
        "OPTIONAL_REFERENCE"
    )


def test_stable_parallel_signals_and_closed_targets():
    search = [opportunity("b", RouteReason.COVERAGE), opportunity("a", RouteReason.COVERAGE),
              opportunity("u", RouteReason.COVERAGE, supported=False),
              opportunity("low", RouteReason.OPTIONAL_REFERENCE, required=False)]
    questions = [QuestionOpportunity(basis="refused", reason=RouteReason.MUST_VISIT_RESOLUTION, required=True)]
    kwargs = dict(questions=questions, closed_question_bases={"refused"}, closed_work_keys={"b"})
    result = select_route(state(search=search, **kwargs))
    assert result == select_route(state(search=list(reversed(search)), **kwargs))
    assert result.target_ids == ["a"]


def test_scope_approval_or_revalidation_precedes_other_actions():
    issues = [{"code": "SCOPE_METADATA_INVALID", "evidence": {"kind": "scope"}}]
    question = QuestionOpportunity(basis="scope", reason=RouteReason.SCOPE_APPROVAL, required=True)
    assert select_route(state(recommendation_issues=issues, questions=[question],
                              scope_revalidation_available=True)).reason_code == "SCOPE_REVALIDATION"
    assert select_route(state(recommendation_issues=issues, questions=[question])).reason_code == "SCOPE_APPROVAL"
    assert select_route(state(recommendation_issues=issues)).action == "PAUSE_BLOCKED"


@pytest.mark.parametrize("reason", [
    RouteReason.MUST_VISIT_RESOLUTION, RouteReason.REQUIRED_PRICE_FACTS,
    RouteReason.PRICED_ALTERNATIVE, RouteReason.REQUIRED_COST_UNCERTAIN, RouteReason.REQUIRED_AVAILABILITY,
])
def test_only_eligible_unanswered_evidence_can_emit_a_question(reason):
    draft = QuestionOpportunity(basis="typed evidence", reason=reason, required=True)
    assert select_route(state(questions=[draft])).action == "ASK_USER"
    assert select_route(state(questions=[draft], closed_question_bases={draft.basis})).action == "BUILD_HANDOFF"
    assert select_route(state(questions=[draft], questions_remaining=0)).action == "BUILD_HANDOFF"


@pytest.mark.parametrize("purpose", [
    RouteReason.COVERAGE, RouteReason.PRICED_ALTERNATIVE, RouteReason.OPTIONAL_REFERENCE,
])
def test_search_requires_capability_and_remaining_batch(purpose):
    query = opportunity("one", purpose)
    assert select_route(state(search=[query])).action == "SEARCH_B"
    assert select_route(state(search=[query], batches_remaining=0)).action == "BUILD_HANDOFF"
    unsupported = query.model_copy(update={"supported": False})
    assert select_route(state(search=[unsupported], search_stop=RouteReason.UNSUPPORTED)).reason_code == "UNSUPPORTED"
