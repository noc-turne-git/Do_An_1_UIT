"""Shared workflow contracts and validated state transitions.

This module defines data and state operations; scheduling belongs to LangGraph.
"""
from typing import Annotated, Literal
from uuid import UUID
import sys
from ai.logging import state_snapshot, log_state_update

from pydantic import Field, model_validator
from ai.agents.budget.contracts import BudgetEvaluation
from ai.orchestration.planning_handoff import PlanningHandoff
from ai.orchestration.interaction_contracts import (
    ConfirmedBudgetFacts, RecommendationIssue, RouteDecision, RouteReason, SearchTarget,
    SupplementalSearchRequest, TargetOutcome,
)
from ai.orchestration.search_quota import SearchCharge, SearchLimits
from ai.orchestration.search_progress import TargetMetrics

from shared.contracts import (
    AnswerHistory, ArtifactReferences, Attempt, BudgetResult, DestinationResult, Itinerary, Minutes, Model,
    NonEmpty,
    PlaceCandidate, PlanningInput, TimeConstraints, TripRequest, ValidationResult,
    WorkflowError, WorkflowState, PendingQuestion,
)

STEPS = ("request_parser", "destination_agent", "constraint_planner", "place_agent",
         "budget_module", "planning_input_builder", "planning_engine", "validator", "explainer")
REFS = ("trip_request_id", "destination_result_id", "time_constraints_id", "candidates_id",
        "costed_candidates_id", "planning_input_id", "itinerary_id", "validation_result_id", None)
OUTPUTS = (TripRequest, DestinationResult, TimeConstraints, list[PlaceCandidate],
           BudgetResult | BudgetEvaluation, PlanningInput | PlanningHandoff, Itinerary, ValidationResult, str)


class ArtifactLineage(Model):
    workflow_id: UUID
    artifact_id: UUID
    input_revision: Minutes
    signature: NonEmpty
    dependency_signature: NonEmpty
    dependencies: ArtifactReferences


class PendingProgress(Model):
    target: SearchTarget
    outcome: TargetOutcome
    accepted_ids: list[str]
    before: TargetMetrics


class InteractionState(Model):
    policy_version: Literal[1] = 1
    workflow_id: UUID
    input_revision: Minutes = 0
    phase: Literal[
        "RUNNING", "WAITING_USER", "WAITING_RECONCILIATION",
        "HANDOFF_READY", "HANDOFF_BLOCKED", "BLOCKED_UPSTREAM",
    ] = "RUNNING"
    decision: RouteDecision | None = None
    lineage: dict[UUID, ArtifactLineage] = Field(default_factory=dict)
    budget_facts: ConfirmedBudgetFacts = Field(default_factory=ConfirmedBudgetFacts)
    recommendation_issues: list[RecommendationIssue] = Field(default_factory=list)
    planning_question_round: Annotated[Minutes, Field(le=3)] = 0
    planning_question_limit: Annotated[Minutes, Field(le=3)] = 3
    closed_question_bases: set[str] = Field(default_factory=set)
    closed_work_keys: set[str] = Field(default_factory=set)
    aliases: dict[str, str] = Field(default_factory=dict)
    approved_subarea_ids: list[str] = Field(default_factory=list)
    scope_checks: set[str] = Field(default_factory=set)
    search_charges: list[SearchCharge] = Field(default_factory=list)
    search_limits: SearchLimits = Field(default_factory=SearchLimits)
    pending_search: SupplementalSearchRequest | None = None
    search_stop: RouteReason | None = None
    pending_progress: list[PendingProgress] = Field(default_factory=list)

    @model_validator(mode="after")
    def consistent_lineage(self):
        if any(key != row.artifact_id or row.workflow_id != self.workflow_id
               or row.input_revision > self.input_revision for key, row in self.lineage.items()):
            raise ValueError("lineage does not belong to the active workflow")
        if self.decision is not None and self.decision.input_revision != self.input_revision:
            raise ValueError("route decision does not belong to the active input revision")
        if self.planning_question_round > self.planning_question_limit:
            raise ValueError("planning question budget exceeded")
        return self


class WorkflowRun(Model):
    mode: str = "development_mock"
    notice: str = "Mock agents, builder, engine and validator; no AI optimization or business validation."
    state: WorkflowState
    pending_questions: list[PendingQuestion] = Field(default_factory=list)
    answers_history: list[AnswerHistory] = Field(default_factory=list)
    attempts: list[Attempt] = Field(default_factory=list)
    errors: list[WorkflowError] = Field(default_factory=list)
    artifacts: dict[UUID, object] = Field(default_factory=dict)
    checkpoints: list[WorkflowState] = Field(default_factory=list)
    final_result: Itinerary | None = None
    explanation: str | None = None


class StateMachine:
    """All updates are revalidated, including nested state and snapshots."""
    def __init__(self, run, persistence=None):
        self.run = run
        self.persistence = persistence

    def update(self, **changes):
        before = state_snapshot(self.run)
        if before is not None:
            caller = sys._getframe(1)
            source = f'{caller.f_globals.get("__name__")}.{caller.f_code.co_name}:{caller.f_lineno}'
            del caller
        for field in ("pending_questions", "answers_history", "attempts", "errors"):
            if field in changes:
                from pydantic import TypeAdapter
                setattr(self.run, field, TypeAdapter(WorkflowRun.model_fields[field].annotation).validate_python(changes.pop(field)))
        data = self.run.state.model_dump()
        data.update(changes)
        self.run.state = WorkflowState.model_validate(data)
        self.run.checkpoints.append(self.run.state.model_copy(deep=True))
        if before is not None:
            log_state_update(self.run, before, source=source)
        if self.persistence:
            self.persistence.sync(self.run)

    def fail(self, step, code, message, retryable=False):
        self.update(status="failed", errors=[*self.run.errors,
                    WorkflowError(step=step, code=(code if code in {
                        "llm_output_invalid", "external_api_error", "planning_input_inconsistent",
                        "solver_error", "validator_internal_error"} else
                        "llm_output_invalid" if code == "output_schema_invalid" else
                        "validator_internal_error" if step == "validator" else
                        "solver_error" if step == "planning_engine" else "planning_input_inconsistent"),
                        message=f"[{code}] {message}", retryable=retryable)])

    def issue_question(self, spec, *, request=None, draft=None, question_id=None):
        """The sole workflow transition that can consume a clarification slot."""
        from ai.orchestration.clarification_questions import prepare_question

        question = prepare_question(spec, draft=draft)
        if self.persistence is not None:
            if request is None:
                raise ValueError('Issuance requires the current TripRequest')
            issued, episode, clarification_round = self.persistence.issue_question(
                self.run, question, request, question_id=question_id)
            self.update(status='clarifying', pending_fields=issued.fields,
                pending_questions=[issued], destination_episode=episode,
                destination_round=episode.destination_round,
                clarification_round=clarification_round)
            return issued
        if getattr(self.run, "interaction", None) is not None:
            from uuid import uuid4
            from ai.orchestration.clarification_questions import attach_identity

            episode = self.run.state.destination_episode
            trip_round = self.run.state.clarification_round
            if question.counter_group == "trip_request":
                trip_round += 1
                round_number = trip_round
            else:
                round_number = episode.destination_round + 1
                episode = type(episode).model_validate(episode.model_dump() | {"destination_round": round_number})
            issued = attach_identity(question, question_id=question_id or uuid4(), episode_id=episode.episode_id,
                                     intent_snapshot=episode.selection_intent, round=round_number)
            self.update(status="clarifying", pending_fields=issued.fields, pending_questions=[issued],
                        destination_episode=episode, destination_round=episode.destination_round,
                        clarification_round=trip_round)
            return issued
        # A draft assembled in memory has no issued identity or budget effect.
        self.update(status='clarifying', pending_fields=question.fields,
                    pending_questions=[question])
        return question

    def clarify(self, fields, *, request=None, draft=None):
        from ai.orchestration.clarification_questions import QuestionSpec

        fields = tuple(dict.fromkeys(fields))
        if self.run.state.clarification_round >= self.run.state.max_clarification_rounds:
            self.fail(self.run.state.current_step, 'missing_required_fields',
                      'No configured default for: ' + ', '.join(fields))
            return
        return self.issue_question(QuestionSpec('trip_request', fields), request=request, draft=draft)


