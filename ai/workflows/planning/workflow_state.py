"""Shared workflow contracts and validated state transitions.

This module defines data and state operations; scheduling belongs to LangGraph.
"""
from typing import Annotated, Literal
from uuid import UUID
import sys
from ai.logging import state_snapshot, log_state_update, log_execution, trace_span

from pydantic import Field, model_validator
from ai.agents.budget.contracts import BudgetEvaluation
from ai.workflows.planning.planning_handoff import PlanningHandoff
from ai.schemas.interaction_contracts import (
    ConfirmedBudgetFacts, RecommendationIssue, RouteDecision, RouteReason, SearchTarget,
    SupplementalSearchRequest, TargetOutcome,
)
from ai.workflows.planning.search_quota import SearchCharge, SearchLimits
from ai.workflows.planning.search_progress import TargetMetrics
from shared.clarification_config import destination_question_allowed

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
    child_ages_asked: bool = Field(default=False, exclude_if=lambda value: not value)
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
        # Publish the complete checkpoint sequence together at graph exit.
        self.run.checkpoints.append(self.run.state.model_copy(deep=True))
        if before is not None:
            log_state_update(self.run, before, source=source)

    def fail(self, step, code, message, retryable=False):
        self.update(status="failed", errors=[*self.run.errors,
                    WorkflowError(step=step, code=(code if code in {
                        "llm_output_invalid", "external_api_error", "planning_input_inconsistent",
                        "solver_error", "validator_internal_error"} else
                        "llm_output_invalid" if code == "output_schema_invalid" else
                        "validator_internal_error" if step == "validator" else
                        "solver_error" if step == "planning_engine" else "planning_input_inconsistent"),
                        message=f"[{code}] {message}", retryable=retryable)])

    def cannot_plan(self, fields):
        """Stop without asking again; a later voluntary edit can resume this run."""
        self.update(status='awaiting_relaxation', pending_questions=[], pending_fields=[],
            errors=[*self.run.errors, WorkflowError(step=self.run.state.current_step,
                code='planning_input_inconsistent', retryable=False,
                message='[missing_required_fields] No authorized value/default for: ' + ', '.join(fields))])

    def issue_question(self, spec, *, request=None, question_id=None):
        """The sole workflow transition that can consume a clarification slot."""
        from ai.workflows.clarification.clarification_questions import askable_fields, prepare_question, QuestionSpec

        # Apply the same gate for persisted and offline/guest issuance. Only a
        # newly issued question consumes a slot; an existing question stays valid.
        if any(q.status == 'open' for q in self.run.pending_questions):
            if self.persistence is None:
                existing = next(q for q in self.run.pending_questions if q.status == 'open')
                proposed = prepare_question(spec)
                if question_id is not None and existing.question_id == question_id and (
                        existing.question, existing.fields, existing.items, existing.kind, existing.options,
                        existing.constraint_proposal) == (
                        proposed.question, proposed.fields, proposed.items, proposed.kind, proposed.options,
                        proposed.constraint_proposal):
                    return existing
                raise ValueError('An issued question is still open')
        elif spec.kind != 'trip_request' and not destination_question_allowed(
                spec.kind, self.run.state.destination_round, self.run.state.max_destination_rounds):
            self.update(status='awaiting_relaxation', pending_questions=[], pending_fields=[])
            return None
        if (request is not None and not spec.constraint_proposal and not spec.resolves_conflict
                and spec.kind != 'destination_choice'):
            fields = askable_fields(request, spec.kind, spec.fields,
                                    parser=self.run.state.current_step == 'request_parser')
            if not fields:
                self.cannot_plan(spec.fields)
                return None
            if fields != spec.fields:
                spec = QuestionSpec(spec.kind, fields)

        log_execution(step='question_builder', event_type='question.fields', phase='selected',
            result={'kind': spec.kind, 'fields': spec.fields,
                    'missing_fields': request.missing_fields if request else [],
                    'reason_code': 'askable_structured_requirements', 'max_items': 3})
        with trace_span('question_builder.build'):
            question = prepare_question(spec)
        if self.persistence is not None:
            if request is None:
                raise ValueError('Issuance requires the current TripRequest')
            issued, episode, clarification_round = self.persistence.issue_question(
                self.run, question, request, question_id=question_id)
            log_execution(step='question_builder', event_type='question.issued', phase='staged',
                result={'question': issued, 'clarification_round': clarification_round,
                        'destination_round': episode.destination_round, 'storage': 'database_transaction'})
            self.update(status='clarifying', pending_fields=issued.fields,
                pending_questions=[issued], destination_episode=episode,
                destination_round=episode.destination_round,
                clarification_round=clarification_round)
            return issued
        # Offline/guest execution has the same actionable contract as persistence.
        from uuid import uuid4
        from ai.workflows.clarification.clarification_questions import attach_identity
        from shared.contracts import DestinationEpisode, SelectionPolicy
        episode = self.run.state.destination_episode
        if episode is None:
            if request is None:
                raise ValueError('Issuance requires the current TripRequest')
            episode = DestinationEpisode(episode_id=uuid4(), request_id=self.run.state.request_id,
                max_destination_rounds=self.run.state.max_destination_rounds,
                **request.destination.model_dump(include=set(SelectionPolicy.model_fields)))
        destination_question = question.counter_group == 'destination'
        counter = episode.destination_round if destination_question else self.run.state.clarification_round
        issued = attach_identity(question, question_id=question_id or uuid4(),
            episode_id=episode.episode_id, intent_snapshot=episode.selection_intent, round=counter + 1)
        log_execution(step='question_builder', event_type='question.issued', phase='completed',
            result={'question': issued, 'counter_group': issued.counter_group, 'round': counter + 1,
                    'storage': 'graph_snapshot'})
        if destination_question:
            episode = episode.model_copy(update={'destination_round': counter + 1})
        self.update(status='clarifying', pending_fields=issued.fields, pending_questions=[issued],
            destination_episode=episode, destination_round=episode.destination_round,
            clarification_round=self.run.state.clarification_round if destination_question else counter + 1)
        return issued

    def clarify(self, fields, *, request=None, wording=None):
        from ai.workflows.clarification.clarification_questions import askable_fields, QuestionSpec

        fields = tuple(dict.fromkeys(fields))
        if request is not None:
            askable = askable_fields(request, 'trip_request', fields)
            if not askable:
                self.cannot_plan(fields)
                return
            fields = askable
        if self.run.state.clarification_round >= self.run.state.max_clarification_rounds:
            self.fail(self.run.state.current_step, 'missing_required_fields',
                      'No configured default for: ' + ', '.join(fields))
            return
        return self.issue_question(QuestionSpec('trip_request', fields, wording=wording), request=request)


