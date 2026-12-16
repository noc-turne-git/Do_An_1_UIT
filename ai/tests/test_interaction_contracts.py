from uuid import UUID

import pytest
from pydantic import ValidationError

from ai.orchestration.interaction_contracts import (
    InitialRecommendationResult, InteractionAnswer, InteractionQuestion, RouteDecision,
    SearchTarget, SupplementalSearchRequest, SupplementalSearchResult,
)
from ai.orchestration.mock_workflow import fixture
from shared.contracts import ArtifactReferences, DestinationResult, PendingQuestion


ID = UUID(int=1)


@pytest.fixture
def batch_payload():
    destination = DestinationResult.model_validate(fixture("destination_result"))
    times = fixture("time_constraints")
    return {
        "operation_id": ID,
        "workflow_id": ID,
        "input_revision": 0,
        "pool_artifact_id": ID,
        "time_constraints_artifact_id": ID,
        "request": fixture("trip_request"),
        "destination": destination,
        "time_constraints": times,
        "targets": [{
            "target_id": "meal",
            "purpose": "COVERAGE",
            "role": "lunch",
            "date": times["days"][0]["date"],
            "window_minutes": [720, 780],
            "requested_count": 1,
            "required": True,
            "area": {
                "destination_artifact_id": ID,
                "area_id": "fixture",
                "region": destination.selected_region,
                "timezone": "Asia/Ho_Chi_Minh",
            },
        }],
        "quota": {
            "max_new_candidates": 2,
            "provider_attempts_remaining": 0,
            "catalog_queries_remaining": 1,
            "llm_attempts_remaining": 0,
        },
    }


@pytest.mark.parametrize("changes", [
    {"window_minutes": [780, 720]},
    {"window_minutes": [0, 1]},
    {"window_minutes": [720, 1441]},
    {"reference_vnd": 0},
    {"comparison_unit": "VND_PER_PERSON_MEAL"},
    {"date": "2040-01-01"},
    {"date": None},
    {"requested_count": True},
])
def test_target_rejects_invalid_basis(batch_payload, changes):
    batch_payload["targets"][0].update(changes)
    with pytest.raises(ValidationError):
        SupplementalSearchRequest.model_validate(batch_payload)


def test_batch_result_round_trip_and_matches_batch(batch_payload):
    batch = SupplementalSearchRequest.model_validate(batch_payload)
    assert SupplementalSearchRequest.model_validate_json(batch.model_dump_json()) == batch
    raw = {
        "operation_id": ID, "input_revision": 0, "pool_artifact_id": ID,
        "candidates": [], "outcomes": [{"target_id": "meal", "status": "NO_MATCH"}],
        "usage": {"catalog_queries": 1},
    }
    result = SupplementalSearchResult.model_validate(raw)
    assert SupplementalSearchResult.model_validate_json(result.model_dump_json()).validate_for(batch) == result
    for outcomes in ([], raw["outcomes"] + [{"target_id": "night", "status": "UNSUPPORTED"}]):
        with pytest.raises(ValueError, match="every requested target"):
            SupplementalSearchResult.model_validate(raw | {"outcomes": outcomes}).validate_for(batch)
    with pytest.raises(ValueError, match="allowance"):
        SupplementalSearchResult.model_validate(raw | {"usage": {"catalog_queries": 2}}).validate_for(batch)
    with pytest.raises(ValidationError):
        SupplementalSearchResult.model_validate(raw | {"usage": {"catalog_queries": -1}})


def test_initial_result_and_decision_carry_typed_evidence():
    recommendation = InitialRecommendationResult.model_validate({
        "places": [], "issues": [{
            "code": "EMPTY_POOL", "evidence": {"kind": "pool", "candidate_count": 0},
        }],
    })
    assert InitialRecommendationResult.model_validate_json(recommendation.model_dump_json()) == recommendation
    route = RouteDecision(input_revision=0, dependency_refs=ArtifactReferences(), action="SEARCH_B",
                          reason_code="COVERAGE", target_ids=["meal"])
    assert RouteDecision.model_validate_json(route.model_dump_json()) == route


def test_public_question_and_answer_round_trip():
    legacy = PendingQuestion.model_validate({
        "question": "Chọn điểm đến", "fields": ["destination.city"], "kind": "destination_choice",
        "question_id": ID, "episode_id": ID, "round": 1, "status": "open",
        "options": [{"city": "Huế", "option_id": "hue", "candidate_id": "hue",
                     "rank": 1, "reason": "Phù hợp yêu cầu"}],
    })
    assert PendingQuestion.model_validate_json(legacy.model_dump_json()) == legacy
    answer = InteractionAnswer.model_validate({
        "question_id": ID, "expected_input_revision": 0,
        "action": {"kind": "confirm_identity", "reference": "Bảo tàng", "place_id": "museum"},
    })
    question = InteractionQuestion.model_validate({
        "question_id": ID, "input_revision": 0, "dependency_fingerprint": "basis",
        "issue": "MUST_VISIT_IDENTITY", "fields": ["destination.must_visit"],
        "evidence": {"kind": "reference", "reference": "Bảo tàng", "match_ids": ["museum"]},
        "options": [{"option_id": "museum", "label": "Bảo tàng", "action": answer.action}],
    })
    assert InteractionQuestion.model_validate_json(question.model_dump_json()) == question
    assert InteractionAnswer.model_validate_json(answer.model_dump_json()) == answer
    with pytest.raises(ValidationError):
        InteractionAnswer.model_validate(answer.model_dump() | {
            "action": {"kind": "approve_scope", "place_id": "museum"},
        })
