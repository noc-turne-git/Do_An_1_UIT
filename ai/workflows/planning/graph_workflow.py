"""Dynamic LangGraph workflow used by HTTP and offline callers.

Components retain their existing contracts. DataRequirement is an explicit,
structured control signal, never inferred from free text or a test call count.
"""
import asyncio
from contextlib import nullcontext
from inspect import signature
from copy import deepcopy
from dataclasses import dataclass
from datetime import date
from math import ceil, isfinite
from time import monotonic
from typing import Literal, TypedDict
from uuid import UUID, uuid4

from langgraph.errors import NodeCancelledError
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field, PrivateAttr, TypeAdapter, ValidationError, field_validator, model_serializer, model_validator
from sqlalchemy.exc import SQLAlchemyError
from ai.logging import (current_diagnostic_identity, diagnostic_scope, log_execution,
                        update_diagnostic_identity, traced, log_transformation, trace_span)
from shared.validation import validate_trip_request
from shared.transport import selected_transport
from shared.budget_scope import requests_only_transport_cost
from shared.clarification_config import destination_question_allowed

from shared.errors import ApplicationError
from ai.agents.runtime.context import execution_identity
from shared.contracts import (AnswerHistory, Attempt, Finding, Model, TripRequest, WorkflowState,
                              DestinationResult, DestinationEpisode, SelectionPolicy, PendingQuestion,
                              RecommendationReport, CandidateRegion,
                              DestinationConversation, Itinerary, PlanningInput, ValidationResult,
                              CHILD_AGES_FIELD, TRIP_COLLECTION_FIELDS, ConstraintProposal)
from ai.planning.constraint_planner import (
    ConstraintPlanningError, PlannerDefaults, actionable_time_fields, missing_planner_preferences,
)
from ai.planning.time_boundaries import clip_time_constraints
from ai.planning.place_references import required_place_references, resolve_places
from ai.planning.requirement_intent import (
    ROOM_CLARIFICATION, unresolved_requirements, unresolved_room_booking,
)
from ai.workflows.planning.workflow_state import InteractionState, OUTPUTS, REFS, STEPS, StateMachine, WorkflowRun
from ai.workflows.clarification.clarification_policy import ClarificationPolicy
from ai.workflows.clarification.clarification_questions import QuestionSpec
from ai.workflows.planning.trip_request_defaults import apply_trip_defaults, MissingTripData
from ai.agents.destination.resolution import (apply_destination_action, apply_resolved_destination,
    delegates_destination, validate_destination_output)
from ai.workflows.destination.response import render_confirmation
from ai.workflows.clarification.clarification_answers import accept_answer, option_request, selected_option, InvalidAnswer
from ai.agents.destination.catalog import area_key
from ai.agents.destination.timezone import apply_destination_timezone
from ai.agents.budget.contracts import BudgetEvaluation, BudgetInput
from ai.agents.budget.coverage import unpriced_meal_provider
from ai.agents.budget.prices import requires_shared_purchase
from ai.workflows.planning.planning_handoff import PlanningHandoff, prepare_planning_handoff
from ai.workflows.planning.planning_handoff import HandoffLineage
from ai.workflows.planning.score_aggregation import ScoreWeights
from ai.workflows.planning.budget_interactions import (
    CHILD_AGES_PENDING_REPLY, apply_budget_answer, discard_stale_price_facts, effective_budget_facts,
)
from ai.workflows.planning.candidate_pool import merge_candidates
from ai.workflows.planning.dependency_invalidation import (
    budget_projection, destination_projection, fingerprint, handoff_projection,
    missing_visit_targets, planner_projection, recommendation_projection, semantic_request,
)
from ai.schemas.interaction_contracts import (
    ApproveScope, InitialRecommendationResult, InteractionQuestion, RecommendationCode, RecommendationIssue, ReferenceEvidence,
    RouteAction, RouteDecision, RouteReason, ScopeEvidence, SearchPurpose,
    SupplementalSearchRequest, SupplementalSearchResult,
)
from ai.workflows.planning.itinerary_edit import (
    EditFailure, ItineraryEdit, accepted_itinerary, apply_baseline, bind_instructions, conflict_explanation, is_accepted,
    restore_accepted, snapshot_accepted, with_accepted_places,
)
from ai.workflows.planning.interaction_runtime import collect_interactions
from ai.workflows.planning.interaction_policy import confirmed_overrun
from ai.workflows.planning.search_quota import SearchLimits, reserve_search
from ai.workflows.planning.search_targets import missing_meal_slots
from ai.agents.recommendation.scoring import pool_cap
from ai.workflows.planning.search_progress import assess_progress, target_metrics
from ai.workflows.planning.progress import report_planning_stage
from ai.workflows.planning.workflow_state import ArtifactLineage, PendingProgress
from ai.workflows.planning.planning_response import (
    PLANNING_FAILURE_MESSAGES, PLANNING_MESSAGES, meal_conflict_text, render_itinerary,
)

UNSCHEDULABLE_SERVICES = {"shared_purchase_unsupported", "boat_transit_unsupported"}
PlanningOutcome = Literal["completed", "blocked", "shared_purchase_unsupported",
                          "boat_transit_unsupported", "infeasible", "timeout", "validation_failed", "error"]

ROOM_BOOKING_QUESTION = (
    "Bạn có thể xác nhận lại số phòng bắt buộc và số đêm lưu trú, "
    "cùng cách phân khách vào từng phòng nếu đã có yêu cầu cụ thể không?"
)


class DataRequirement(Exception):
    """Adapter cannot finish until a provider refreshes its data.

    Allowed providers are upstream modules only. The normal dependency walk
    then rebuilds all invalidated consumers, including the requesting module.
    """
    def __init__(self, provider: str, reason: str, *, exclude_place_ids=()):
        super().__init__(reason)
        self.provider = provider
        self.reason = reason
        self.exclude_place_ids = list(exclude_place_ids)


class GraphLimits(Model):
    max_clarifications: int = Field(default=3, ge=0)
    max_repair_rounds: int = Field(default=3, ge=0)
    max_revisions: int = Field(default=8, ge=0)
    max_retries: int = Field(default=3, ge=0)
    max_transitions: int = Field(default=80, ge=1)
    max_candidates: int = Field(default=400, ge=100)


# Chat replans of one turn, whatever the reason. The turn deadline bounds them as well.
MAX_CHAT_REPLANS = 2
# Left over after another solver run, for adaptation, validation and publishing.
IMPROVEMENT_RESERVE_SECONDS = 5


@dataclass(frozen=True)
class SavedPlan:
    """Best valid itinerary of the turn, with the artifacts it was built from."""
    outputs: dict
    artifacts: dict
    completed_steps: list
    errors: list
    solver_input: PlanningInput
    recommendation_report: RecommendationReport | None
    aliases: dict | None
    input_revision: int | None
    accepted: bool

    def __deepcopy__(self, memo):
        return self  # Never edited. Restoring copies the outputs.


class GraphRun(WorkflowRun):
    mode: str = "development_mock_langgraph"
    outputs: dict[str, object] = Field(default_factory=dict)
    history: list[dict] = Field(default_factory=list)
    user_updates: list[dict] = Field(default_factory=list)
    visits: dict[str, int] = Field(default_factory=dict)
    transitions: int = 0
    turn_start_transitions: int = 0
    revisions: int = 0
    repair_rounds: int = 0
    retries: int = 0
    last_random_seed: int | None = None
    route_provider: str | None = None
    route_reason: str | None = None
    exclude_place_ids: list[str] = Field(default_factory=list)
    candidate_limit: int = 100
    stop_reason: str | None = None
    limits: GraphLimits | None = None
    trip_request_fields: list[str] = Field(default_factory=list)
    destination_info_fields: list[str] = Field(default_factory=list)
    awaiting_final_resolve: bool = False
    selection_question: PendingQuestion | None = None
    destination_conversation: DestinationConversation = Field(default_factory=DestinationConversation)
    resolved_destination: DestinationResult | None = None
    destination_confirmation: str | None = None
    itinerary_requested: bool = True
    recommendation_report: RecommendationReport | None = None
    interaction: InteractionState | None = None
    solver_input: PlanningInput | None = None
    planning_outcome: PlanningOutcome | None = None
    planning_failure_code: str | None = Field(default=None, exclude_if=lambda value: value is None)
    preference_offer_id: UUID | None = None
    edit: ItineraryEdit | None = Field(default=None, exclude_if=lambda value: value is None)
    highest_revision: int = Field(default=0, exclude_if=lambda value: not value)
    _edit_failure: EditFailure | None = PrivateAttr(default=None)
    _best: SavedPlan | None = PrivateAttr(default=None)
    _replanned: set[str] = PrivateAttr(default_factory=set)  # Stages already sent back to in this turn.

    @field_validator("outputs", mode="before")
    @classmethod
    def restore_outputs(cls, value):
        return {step: TypeAdapter(OUTPUTS[STEPS.index(step)]).validate_python(output)
                for step, output in value.items()}

    @model_serializer(mode="wrap")
    def serialize_interaction(self, handler):
        data = handler(self)
        if self.preference_offer_id is None:
            data.pop("preference_offer_id", None)
        if self.interaction is None:
            data.pop("interaction", None)
        if self.solver_input is None:
            data.pop("solver_input", None)
        if self.planning_outcome is None:
            data.pop("planning_outcome", None)
        return data

    @model_validator(mode="after")
    def validate_interaction(self):
        handoff = self.outputs.get("planning_input_builder")
        itinerary = self.outputs.get("planning_engine")
        validation = self.outputs.get("validator")
        if self.planning_outcome is not None or self.solver_input is not None:
            if not isinstance(handoff, PlanningHandoff) or self.state.artifacts.planning_input_id is None:
                raise ValueError("runtime planning requires the active handoff")
        if isinstance(handoff, PlanningHandoff):
            if self.solver_input is not None and self.solver_input.trip_id != self.state.trip_id:
                raise ValueError("solver input belongs to another trip")
            if itinerary is not None and (self.solver_input is None or self.state.artifacts.itinerary_id is None):
                raise ValueError("runtime itinerary requires its solver input and artifact")
            if validation is not None and (itinerary is None or self.state.artifacts.validation_result_id is None):
                raise ValueError("runtime validation requires its itinerary and artifact")
            if self.final_result is not None or self.planning_outcome == "completed":
                if (self.state.status != "completed" or self.planning_outcome != "completed"
                    or self.final_result is None or self.final_result != itinerary or itinerary.status != "feasible"
                    or validation is None or not validation.is_valid or validation.suggested_action != "accept"
                    or self.state.artifacts.validation_result_id is None):
                    raise ValueError("only an accepted itinerary can be the final result")
        if self.interaction is None:
            return self
        if self.interaction.workflow_id != self.state.request_id:
            raise ValueError("interaction snapshot belongs to another workflow")
        if not self.interaction.lineage.keys() <= self.artifacts.keys():
            raise ValueError("snapshot is missing an artifact referenced by lineage")
        for step, field in zip(STEPS, REFS):
            identifier = getattr(self.state.artifacts, field) if field else None
            if identifier is None:
                continue
            entry = self.interaction.lineage.get(identifier)
            if entry is None or step not in self.outputs:
                raise ValueError("active reference has no corresponding lineage and output")
            adapter = TypeAdapter(OUTPUTS[STEPS.index(step)])
            stored = self.artifacts[identifier]
            dumped = adapter.dump_python(self.outputs[step], mode="json")
            if entry.signature != fingerprint(stored) or (
                    dumped != stored and adapter.validate_python(stored) != self.outputs[step]):
                raise ValueError("active artifact differs from its signed snapshot")
        pending = [question for question in self.pending_questions if question.status == "open"]
        if len(pending) > 1:
            raise ValueError("only one question can be open in an interaction snapshot")
        if self.interaction.pending_search is not None:
            claim = self.interaction.pending_search
            if (claim.workflow_id != self.state.request_id or claim.input_revision != self.interaction.input_revision
                or claim.pool_artifact_id != self.state.artifacts.candidates_id):
                raise ValueError("pending search refers to a different input revision or pool")
        if isinstance(handoff, PlanningHandoff):
            if handoff.lineage is None or handoff.lineage.workflow_id != self.state.request_id:
                raise ValueError("handoff has no lineage for the active workflow")
            refs = self.state.artifacts.model_copy(update={
                "planning_input_id": None, "itinerary_id": None, "validation_result_id": None})
            if handoff.lineage.refs != refs or handoff.lineage.input_revision != self.interaction.input_revision:
                raise ValueError("handoff refers to different input artifacts")
            if (handoff.request != self.outputs.get("request_parser")
                    or handoff.destination != self.outputs.get("destination_agent")
                    or handoff.time_constraints != self.outputs.get("constraint_planner")
                    or handoff.budget_evaluation != self.outputs.get("budget_module")):
                raise ValueError("handoff payload differs from the active input artifacts")
            if itinerary is not None:
                entry = self.interaction.lineage[self.state.artifacts.itinerary_id]
                if (entry.dependencies.planning_input_id != self.state.artifacts.planning_input_id
                    or entry.input_revision != self.interaction.input_revision
                    or entry.dependency_signature != fingerprint(self.solver_input)):
                    raise ValueError("itinerary refers to different solver input or handoff")
            if validation is not None:
                entry = self.interaction.lineage[self.state.artifacts.validation_result_id]
                if (entry.dependencies.itinerary_id != self.state.artifacts.itinerary_id
                    or entry.dependencies.planning_input_id != self.state.artifacts.planning_input_id
                    or entry.input_revision != self.interaction.input_revision
                    or entry.dependency_signature != fingerprint((self.solver_input, itinerary))):
                    raise ValueError("validation refers to a different itinerary or handoff")
        return self


class GraphState(TypedDict):
    run: GraphRun
    request: TripRequest
    current_date: date
    answer_raw: str | None
    previous_request: TripRequest | None
    answer: AnswerHistory | None
    parsed_input: bool
    resume_pending: bool
    destination_action: str
    destination_input_applied: bool
    user_changed_fields: list[str]
    handoff_deadline: float | None
    replan_outcome: PlanningOutcome | None
    replan_failure_code: str | None
    last_solve_signature: str | None


class LangGraphOrchestrator:
    def __init__(self, components, *, defaults, configuration=None, limits=None,
                 clarification_defaults=None, clarification_policy=None, persistence=None,
                 require_destination_timezone=False, stop_after=None, budget_agent=None,
                 place_score_ceiling=1.1, score_weights=None, interactions_enabled=False,
                 interactions_account_only=False, search_limits=None, execute_handoff=False,
                 handoff_timeout_seconds=60, routing_provider_factory=None):
        self.persistence = persistence
        self.preference_offer = None
        self.child_ages_asked = False
        self.require_destination_timezone = require_destination_timezone
        if stop_after is not None and stop_after not in STEPS:
            raise ValueError('Unknown workflow checkpoint')
        self.stop_after = stop_after
        self.components = components
        self.budget_agent = budget_agent
        self.execute_handoff = execute_handoff
        self.handoff_timeout_seconds = handoff_timeout_seconds
        self.routing_provider_factory = routing_provider_factory
        self.interactions_enabled = interactions_enabled
        self.interactions_account_only = interactions_account_only
        self.search_limits = search_limits or SearchLimits()
        if not isfinite(place_score_ceiling) or place_score_ceiling <= 0:
            raise ValueError('Place score ceiling must be finite and positive')
        self.place_score_ceiling = place_score_ceiling
        self.score_weights = score_weights
        self.defaults = deepcopy(defaults)
        self.configuration = deepcopy(configuration or {})
        self.limits = limits or GraphLimits()
        self.clarification_policy = clarification_policy or ClarificationPolicy(
            max_clarification_rounds=self.limits.max_clarifications)
        self.limits = self.limits.model_copy(update={
            'max_clarifications': self.clarification_policy.max_clarification_rounds})
        # Retained for old callers; arbitrary maps are never applied as policy.
        self.clarification_defaults = deepcopy(clarification_defaults or {})
        builder = StateGraph(GraphState)
        routes = {name: name for name in (*STEPS, "halt", "interaction_question", "supplemental_search", "chat_handoff", END)}
        for step in STEPS:
            builder.add_node(step, self._node(step))
            builder.add_conditional_edges(step, self._route, routes)
        builder.add_node("interaction_question", self._interaction_question)
        builder.add_node("supplemental_search", self._supplemental_search)
        builder.add_node("chat_handoff", self._chat_handoff)
        builder.add_conditional_edges("interaction_question", self._route, routes)
        builder.add_conditional_edges("supplemental_search", self._route, routes)
        builder.add_conditional_edges("chat_handoff", self._route, routes)
        builder.add_node("halt", self._halt)
        builder.add_edge("halt", END)
        builder.add_conditional_edges(START, self._route, routes)
        self.graph = builder.compile()

    def _route(self, state):
        """Called by LangGraph after each node; no component is invoked here."""
        r = state["run"]
        def route(target, reason):
            log_execution(run_id=r.state.request_id, trip_id=r.state.trip_id, step=r.state.current_step,
                event_type='workflow.route', phase='selected', result={
                    'target': 'END' if target == END else target, 'reason': reason,
                    'status': r.state.status, 'transitions': r.transitions,
                    'completed_steps': r.state.completed_steps, 'route_provider': r.route_provider,
                    'current_node': r.state.current_step,
                    'interaction_decision': r.interaction.decision if r.interaction else None,
                    'missing_fields': r.outputs['request_parser'].missing_fields if 'request_parser' in r.outputs else [],
                    'pending_questions': r.pending_questions,
                    'evaluated': {'awaiting_final_resolve': r.awaiting_final_resolve,
                        'itinerary_requested': r.itinerary_requested,
                        'stop_reason': r.stop_reason, 'visits': r.visits, 'revisions': r.revisions,
                        'retries': r.retries, 'limits': self.limits,
                        'planning_status': r.outputs['planning_engine'].status if 'planning_engine' in r.outputs else None,
                        'validator_action': r.outputs['validator'].suggested_action if 'validator' in r.outputs else None}})
            return target
        if r.preference_offer_id is not None:
            return route(END, 'travel_preference_confirmation')
        if (self.preference_offer is not None and state.get('answer_raw') is None and state.get('previous_request') is not None
                and r.route_provider != 'request_parser' and r.state.status == 'planning'
                and not state.get('resume_pending') and not r.pending_questions
                and self._maybe_offer_preferences(r, r.outputs.get('request_parser') or state['request'])):
            return route(END, 'travel_preference_confirmation')
        if r.awaiting_final_resolve:
            if r.interaction:
                r.interaction.phase = "WAITING_RECONCILIATION"
            return route(END, 'awaiting_final_resolve')
        if r.state.status in {"completed", "failed", "clarifying", "awaiting_relaxation"}:
            if r.interaction and not (r.state.status == "completed" and self.execute_handoff):
                r.interaction.phase = "WAITING_USER" if r.state.status == "clarifying" else "BLOCKED_UPSTREAM"
            return route(END, 'terminal_or_waiting_state')
        if state.get("replan_outcome") and r.transitions - r.turn_start_transitions >= self.limits.max_transitions:
            return route('halt', 'transition_limit')
        pending_search = r.interaction.pending_search if r.interaction else None
        if pending_search and any(target.solver_shortage for target in pending_search.targets):
            if state.get("resume_pending") and self.persistence is not None:
                return route("supplemental_search", "resume_reserved_search")
            return route(END, "awaiting_search_reconciliation")
        handoff = r.outputs.get('planning_input_builder')
        if (isinstance(handoff, PlanningHandoff) and self.execute_handoff and self.stop_after is None
                and r.itinerary_requested and r.route_provider in {None, 'planning_engine'}):
            if r.planning_outcome is not None:
                return route(END, 'planning_handoff_checkpoint')
            if r.transitions - r.turn_start_transitions >= self.limits.max_transitions:
                return route('halt', 'transition_limit')
            return route('chat_handoff', r.route_reason or 'solve_chat_handoff')
        if (state.get("replan_outcome") == "infeasible" and r.route_provider == "place_agent"
                and r.interaction and "planning_engine" in r.outputs
                and getattr(self.components.place_agent, "supplemental_capabilities", None)):
            return route("supplemental_search", r.route_reason)
        if state.get("replan_outcome") and r.route_provider in {"place_agent", "budget_module", "constraint_planner"}:
            return route(r.route_provider, r.route_reason)
        if r.interaction:
            return self._route_interactions(r, route, resume_pending=state.get("resume_pending", False),
                                            replanning=bool(state.get("replan_outcome")))
        if not r.route_provider and isinstance(r.outputs.get('planning_input_builder'), PlanningHandoff):
            return route(END, 'planning_handoff_checkpoint')
        if self.stop_after in r.outputs and (not r.route_provider or
                r.route_provider == self.stop_after == 'place_agent'):
            return route(END, 'requested_checkpoint')
        if r.stop_reason or r.transitions - r.turn_start_transitions >= self.limits.max_transitions:
            return route('halt', r.stop_reason or 'transition_limit')
        if r.route_provider:
            target = r.route_provider
        else:
            o = r.outputs
            if "planning_engine" in o and o["planning_engine"].status in {"infeasible", "partial"}:
                target = "place_agent"
            elif "validator" in o and o["validator"].suggested_action == "replan":
                target = self._validator_replan_target({v.rule for v in o["validator"].violations})
            else:
                target = next((s for s in STEPS if s not in o), END)
        if target == END:
            return route(END, 'all_steps_complete')
        if target == "place_agent" and r.recommendation_report is not None:
            r.stop_reason = "place_recommendation_limit"
            return route('halt', r.stop_reason)
        if r.visits.get(target, 0) and r.revisions >= self.limits.max_revisions:
            return route('halt', 'revision_limit')
        if target == "planning_engine" and r.visits.get(target, 0):
            maximum = min(self.limits.max_retries, r.outputs["planning_input_builder"].solver_config.max_retries)
            if r.retries >= maximum:
                return route('halt', 'retry_limit')
        # Refresh prerequisites before invoking the requested provider.
        next_step = next((s for s in STEPS[:STEPS.index(target)] if s not in r.outputs), target)
        return route(next_step, r.route_reason or ('refresh_prerequisite' if next_step != target else 'next_step'))

    def _interaction_inputs(self, run, *, solver_replan=False):
        keys = ("request_parser", "destination_agent", "constraint_planner", "place_agent")
        data = self._budget_input(run, run.outputs) if all(key in run.outputs for key in keys) else None
        return collect_interactions(run, data, self.components.place_agent, run.interaction.search_limits,
                                    shared_purchase_limit=self.execute_handoff, solver_replan=solver_replan,
                                    child_ages_asked=self.child_ages_asked)

    def _route_interactions(self, run, log_route, *, resume_pending=False, replanning=False):
        interaction = run.interaction
        if self.budget_agent is None:
            interaction.phase = "BLOCKED_UPSTREAM"
            return log_route(END, "budget_agent_unavailable")
        if run.route_provider == "request_parser" or "request_parser" not in run.outputs:
            return log_route("request_parser", "input_revision")
        if self.stop_after in run.outputs and not run.route_provider:
            interaction.decision = RouteDecision(
                input_revision=interaction.input_revision, dependency_refs=run.state.artifacts,
                action=RouteAction.STOP, reason_code=RouteReason.REQUESTED_CHECKPOINT,
            )
            return log_route(END, "requested_checkpoint")
        if interaction.pending_search and resume_pending and self.persistence is not None:
            return log_route("supplemental_search", "resume_reserved_search")
        handoff = run.outputs.get("planning_input_builder")
        if isinstance(handoff, PlanningHandoff):
            interaction.phase = ("HANDOFF_READY" if handoff.readiness in {"READY", "READY_WITH_WARNINGS"}
                                 else "HANDOFF_BLOCKED")
            return log_route(END, "planning_handoff_checkpoint")
        if run.transitions >= self.limits.max_transitions:
            interaction.phase = "BLOCKED_UPSTREAM"
            return log_route(END, "transition_limit")
        evaluation = run.outputs.get("budget_module")
        decision, drafts, _, scope, _ = self._interaction_inputs(run)
        if self.execute_handoff and evaluation and any(
                item.must_visit and requires_shared_purchase(item) for item in evaluation.places):
            if (interaction.planning_question_round < interaction.planning_question_limit
                    and self.limits.max_transitions - run.transitions > 2):
                standalone = next((draft for draft in drafts
                    if draft.opportunity.basis not in interaction.closed_question_bases
                    and any(option.option_id.startswith("standalone_ticket_") for option in draft.question.options)),
                    None)
                if standalone is not None:
                    interaction.decision = RouteDecision(
                        input_revision=interaction.input_revision, dependency_refs=run.state.artifacts,
                        action=RouteAction.ASK_USER, reason_code=RouteReason.REQUIRED_PRICE_FACTS,
                        diagnostic_keys=[standalone.opportunity.basis],
                    )
                    return log_route("interaction_question", RouteReason.REQUIRED_PRICE_FACTS.value)
            interaction.decision = RouteDecision(
                input_revision=interaction.input_revision, dependency_refs=run.state.artifacts,
                action=RouteAction.BUILD_HANDOFF, reason_code=RouteReason.SHARED_PURCHASE_UNSUPPORTED,
            )
            return log_route("planning_input_builder", RouteReason.SHARED_PURCHASE_UNSUPPORTED.value)
        route_map = {
            RouteAction.RUN_A: "destination_agent", RouteAction.RUN_CONSTRAINTS: "constraint_planner",
            RouteAction.RUN_B: "place_agent", RouteAction.RUN_C: "budget_module",
            RouteAction.ASK_USER: "interaction_question", RouteAction.SEARCH_B: "supplemental_search",
            RouteAction.BUILD_HANDOFF: "planning_input_builder",
        }
        target = route_map.get(decision.action, END)
        if (replanning and evaluation is not None and (
                target == "supplemental_search"
                or target == "interaction_question" and run._best is not None and run._best.accepted)):
            # The graph has already refreshed a provider in this round. Let the
            # resulting handoff determine whether any further search is needed.
            # An itinerary that can be published needs no further question either.
            target = "planning_input_builder"
            decision = decision.model_copy(update={"action": RouteAction.BUILD_HANDOFF,
                                                   "target_ids": [], "diagnostic_keys": []})
        interactive_action = target in {"supplemental_search", "interaction_question"}
        if interactive_action and self.limits.max_transitions - run.transitions <= 2:
            interaction.search_stop = RouteReason.QUOTA_EXHAUSTED
            if "budget_module" in run.outputs and self.limits.max_transitions - run.transitions > 0:
                target = "planning_input_builder"
                decision = decision.model_copy(update={"action": RouteAction.BUILD_HANDOFF,
                                                       "reason_code": RouteReason.QUOTA_EXHAUSTED,
                                                       "target_ids": [], "diagnostic_keys": []})
            else:
                target = "budget_module" if "place_agent" in run.outputs else END
        if target != END and run.visits.get(target) and run.revisions >= self.limits.max_revisions:
            target = END
            run.stop_reason = "revision_limit"
            interaction.phase = "BLOCKED_UPSTREAM"
        if decision.reason_code == RouteReason.SCOPE_REVALIDATION and target == "destination_agent":
            interaction.scope_checks.add(scope)
            run.route_reason = decision.reason_code.value
        interaction.decision = decision
        if target == END and decision.action == RouteAction.PAUSE_BLOCKED:
            interaction.phase = ("WAITING_RECONCILIATION" if interaction.pending_search else "BLOCKED_UPSTREAM")
        return log_route(target, decision.reason_code.value)

    async def _interaction_question(self, state):
        run = state["run"].model_copy(deep=True)
        _, drafts, _, _, _ = self._interaction_inputs(run)
        interaction = run.interaction
        selected = next(item for item in drafts if item.opportunity.basis == interaction.decision.diagnostic_keys[0])
        episode = run.state.destination_episode
        question = PendingQuestion(
            question=selected.prompt, fields=selected.question.fields, kind="planning_interaction",
            question_id=selected.question.question_id, episode_id=episode.episode_id,
            round=interaction.planning_question_round + 1, status="open",
            intent_snapshot=episode.selection_intent, interaction=selected.question.model_dump(mode="json"),
        )
        if self.persistence:
            question = self.persistence.issue_planning_question(run, question)
        if CHILD_AGES_FIELD in question.fields:
            interaction.child_ages_asked = True
        run.transitions += 1
        interaction.planning_question_round = question.round
        interaction.phase = "WAITING_USER"
        interaction.decision = interaction.decision.model_copy(update={"question_id": question.question_id})
        StateMachine(run).update(status="clarifying", pending_fields=question.fields, pending_questions=[question])
        return {"run": run}

    async def _supplemental_search(self, state):
        run = state["run"].model_copy(deep=True)
        interaction = run.interaction
        if interaction.pending_search is not None:
            batch = self.persistence.resume_supplemental_search(interaction.pending_search)
            if batch is None:
                return {"run": run, "resume_pending": False}
            return await self._complete_supplemental_search(run, batch)
        solver_replan = (state.get("replan_outcome") == "infeasible" and run.route_provider == "place_agent")
        _, _, opportunities, _, capability = self._interaction_inputs(run, solver_replan=solver_replan)
        indexed = {item.target.target_id: item.target for item in opportunities}
        if solver_replan:
            targets = [item.target for item in opportunities
                       if item.supported and item.work_key not in interaction.closed_work_keys]
            targets = targets[:min(interaction.search_limits.targets_per_batch,
                                  capability.catalog_queries + capability.provider_attempts)]
            interaction.decision = RouteDecision(
                input_revision=interaction.input_revision, dependency_refs=run.state.artifacts,
                action=RouteAction.SEARCH_B, reason_code=RouteReason.COVERAGE,
                target_ids=[target.target_id for target in targets],
            )
        else:
            targets = [indexed[key] for key in interaction.decision.target_ids]
        refs = run.state.artifacts
        charge = reserve_search(interaction.search_limits, interaction.search_charges,
                                interaction.input_revision, targets, capability=capability)
        run.transitions += 1
        if charge is None:
            if solver_replan:
                run.route_provider = None
                self._stop_chat_planning(run, "infeasible", state.get("replan_failure_code"))
                return {"run": run}
            interaction.search_stop = RouteReason.QUOTA_EXHAUSTED
            interaction.closed_work_keys.update(target.target_id for target in targets)
            return {"run": run}
        batch = SupplementalSearchRequest(
            operation_id=uuid4(), workflow_id=run.state.request_id, input_revision=interaction.input_revision,
            pool_artifact_id=refs.candidates_id, time_constraints_artifact_id=refs.time_constraints_id,
            request=run.outputs["request_parser"], destination=run.outputs["destination_agent"],
            time_constraints=run.outputs["constraint_planner"], targets=targets, quota=charge.allowance,
            trip_id=run.state.trip_id,
            popularity_cap=pool_cap(place.user_rating_count for place in run.outputs["place_agent"]
                                    if place.category != "hotel"),
            provider_trip_limit=((run.recommendation_report.request_limit if run.recommendation_report else 0)
                                 + interaction.search_limits.provider_attempts_per_workflow)
            if charge.allowance.provider_attempts_remaining else None,
        )
        interaction.pending_search = batch
        interaction.phase = "WAITING_RECONCILIATION"
        interaction.search_charges.append(charge.model_copy(update={"operation_id": batch.operation_id}))
        interaction.decision = interaction.decision.model_copy(update={"operation_id": batch.operation_id})
        if solver_replan:
            run.route_provider = None
        if self.persistence:
            batch = self.persistence.begin_supplemental_search(run, batch, interaction.search_limits, capability)
            if batch is None:
                return {"run": run}
        return await self._complete_supplemental_search(run, batch)

    async def _complete_supplemental_search(self, run, batch):
        update = await self._dispatch_supplemental(run, batch)
        updated = update["run"]
        if (any(target.solver_shortage for target in batch.targets)
                and "budget_module" in updated.outputs and updated.interaction.pending_search is None):
            self._stop_chat_planning(updated, "infeasible", run.planning_failure_code)
        return update

    async def _dispatch_supplemental(self, run, batch):
        best, replanned = run._best, run._replanned
        report_planning_stage('finding_places', run.outputs.get('request_parser'))
        try:
            raw = await self.components.place_agent.search_supplemental(batch)
            result = SupplementalSearchResult.model_validate(raw).validate_for(batch)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log_execution(workflow_id=run.state.request_id, step="supplemental_search",
                          event_type="workflow.search", phase="ambiguous", error=exc,
                          result={"operation_id": batch.operation_id})
            if self.persistence:
                await asyncio.to_thread(self.persistence.mark_supplemental_ambiguous, run, batch)
            return {"run": run, "resume_pending": False}
        if self.persistence:
            run = await asyncio.to_thread(
                self.persistence.finish_supplemental_search,
                run, result, lambda active, delta: self._merge_supplemental(run, active, delta))
        else:
            self._merge_supplemental(run, batch, result)
        run._best, run._replanned = best, replanned  # Persistence may return a reloaded run.
        return {"run": run, "resume_pending": False}

    def _merge_supplemental(self, run, batch, result):
        interaction = run.interaction
        outputs = run.outputs
        prior = outputs.get("budget_module")
        mandatory = set(interaction.budget_facts.must_visit_place_ids)
        mandatory.update(place.place_id for place in [*outputs["place_agent"], *result.candidates]
                         if place.source.type == "user_requested")
        coverage_ids = ({place.place_id for place in prior.places if place.ratings and place.price_min is not None}
                        if prior else set())
        merge = merge_candidates(
            outputs["place_agent"], result.candidates, max_pool=self.limits.max_candidates,
            max_new=batch.quota.max_new_candidates, must_ids=mandatory,
            avoid_refs=batch.request.destination.avoid_places, aliases=interaction.aliases,
            coverage_ids=coverage_ids,
        )
        interaction.aliases = merge.aliases
        interaction.pending_search = None
        interaction.phase = "RUNNING"
        for index, charge in enumerate(interaction.search_charges):
            if charge.operation_id == batch.operation_id:
                interaction.search_charges[index] = charge.model_copy(update={
                    "state": "committed", "usage": result.usage,
                })
                break
        outcomes = {outcome.target_id: outcome for outcome in result.outcomes}
        refreshed_prices = set()
        for target in batch.targets:
            outcome = outcomes[target.target_id]
            # The catalog adapter currently offers one page per target.
            interaction.closed_work_keys.add(target.target_id)
            if target.purpose == SearchPurpose.RESOLVE_MUST_VISIT and len(outcome.place_ids) > 1:
                interaction.recommendation_issues.append(RecommendationIssue(
                    code="UNRESOLVED_MUST_VISIT", reference=target.must_visit_reference, place_ids=outcome.place_ids,
                    evidence=ReferenceEvidence(reference=target.must_visit_reference, match_ids=outcome.place_ids),
                ))
            if (target.purpose == SearchPurpose.RECHECK_SAME_PLACE
                and outcome.price_evidence.get(target.same_place_id) == "CATALOG_RECORD_PRESENT"):
                refreshed_prices.add(target.same_place_id)
            accepted = set(merge.added_ids) | refreshed_prices
            if accepted.intersection(outcome.place_ids):
                interaction.pending_progress.append(PendingProgress(
                    target=target, outcome=outcome, accepted_ids=sorted(accepted),
                    before=target_metrics(target, prior, batch.time_constraints),
                ))
            else:
                stop = assess_progress(target, outcome, [], None, None)
                interaction.search_stop = RouteReason(stop)
        if merge.candidates != outputs["place_agent"]:
            self._invalidate(run, "budget_module")
            self._save(run, "place_agent", merge.candidates)
        elif refreshed_prices:
            self._invalidate(run, "budget_module")
        run.history.append({
            "event": "supplemental_search", "operation_id": str(batch.operation_id),
            "added": merge.added_ids, "duplicate": merge.duplicate_count, "rejected": merge.rejected_ids,
            "reviewed_prices": sorted(refreshed_prices), "evicted": merge.evicted_ids,
            "usage": result.usage.model_dump(mode="json"),
        })

    async def _halt(self, state):
        r = state["run"].model_copy(deep=True)
        reason = r.stop_reason or ("transition_limit" if r.transitions - r.turn_start_transitions >= self.limits.max_transitions
                                  else "retry_limit")
        if state.get("replan_outcome"):
            self._stop_chat_planning(r, state["replan_outcome"], state.get("replan_failure_code"))
            r.stop_reason = reason
            return {"run": r}
        message = ("Recommendation completed its search pass for this trip"
                   if reason == "place_recommendation_limit" else "Workflow stopped at configured limit")
        StateMachine(r).fail(r.state.current_step, reason, message)
        r.final_result = None
        r.explanation = None
        r.stop_reason = reason
        r.history.append(dict(event="halt", reason=reason, transitions=r.transitions))
        log_execution(run_id=r.state.request_id, trip_id=r.state.trip_id, step='halt',
            event_type='workflow.halt', phase='completed', result={'reason': reason, 'state': r.state})
        return {"run": r}

    def _invalidate(self, r, step):
        index = STEPS.index(step)
        if index <= STEPS.index('place_agent'):
            r.recommendation_report = None
            if r.interaction:
                r.interaction.recommendation_issues = []
                r.interaction.aliases = {}
        removed = [s for s in STEPS[index:] if s in r.outputs]
        for s in STEPS[index:]:
            r.outputs.pop(s, None)
        refs = r.state.artifacts.model_dump()
        for ref in REFS[index:]:
            if ref:
                refs[ref] = None
        StateMachine(r).update(artifacts=refs,
                               completed_steps=[s for s in r.state.completed_steps if s not in STEPS[index:]])
        r.final_result = None
        r.explanation = None
        if index <= STEPS.index("planning_engine"):
            r.solver_input = None
        r.planning_outcome = None
        r.planning_failure_code = None
        return removed

    def _stage_projection(self, run, step):
        outputs = run.outputs
        if run.solver_input is not None:
            if step == "planning_engine":
                return run.solver_input
            if step == "validator":
                return run.solver_input, outputs["planning_engine"]
        request = outputs["request_parser"]
        destination = outputs.get("destination_agent")
        times = outputs.get("constraint_planner")
        if step == "request_parser":
            return request
        if step == "destination_agent":
            return destination_projection(request, destination)
        if step == "constraint_planner":
            return planner_projection(request, destination, self.defaults)
        if step == "place_agent":
            return recommendation_projection(request, destination, times, run.interaction.approved_subarea_ids)
        places = outputs["place_agent"]
        if step == "budget_module":
            data = self._budget_input(run, outputs)
            facts = data.model_dump(include={"must_visit_place_ids", "must_visit_resolutions",
                                             "accommodation_nights", "price_selections"}, mode="json")
            visit_only = (set(required_place_references(request))
                          - set(required_place_references(request, visits=False)))
            if visit_only and facts["must_visit_resolutions"] is not None:
                facts["must_visit_resolutions"] = {ref: key for ref, key in facts["must_visit_resolutions"].items()
                                                   if ref not in visit_only}
                facts["must_visit_place_ids"] = sorted({
                    key for key in facts["must_visit_resolutions"].values() if key})
            return budget_projection(request, destination, times, places, facts)
        return handoff_projection(request, destination, times, places, outputs["budget_module"],
                                  self._score_weights(request), self.place_score_ceiling)

    def _score_weights(self, request):
        if self.score_weights is not None:
            return self.score_weights
        return ScoreWeights(place_weight=1, budget_weight=0)

    def _save(self, r, step, value):
        r.outputs[step] = deepcopy(value)
        ref = REFS[STEPS.index(step)]
        if ref:
            artifact_id = uuid4()
            r.artifacts[artifact_id] = TypeAdapter(OUTPUTS[STEPS.index(step)]).dump_python(value, mode="json")
            refs = r.state.artifacts.model_dump()
            if r.interaction:
                # Record the producer's current upstream refs. The new output has its own ID.
                inputs = {name: refs[name] for name in REFS[:STEPS.index(step)] if name}
                r.interaction.lineage[artifact_id] = ArtifactLineage(
                    workflow_id=r.state.request_id, artifact_id=artifact_id, input_revision=r.interaction.input_revision,
                    signature=fingerprint(r.artifacts[artifact_id]), dependencies=inputs,
                    dependency_signature=fingerprint(self._stage_projection(r, step)),
                )
            refs[ref] = artifact_id
            StateMachine(r).update(artifacts=refs)
            if self.persistence:
                started = monotonic()
                self.persistence.save(r, step, value, artifact_id)
                log_execution(step=step, event_type="planning.persistence_timing", phase="completed",
                              result={"seconds": monotonic() - started})
        completed = list(dict.fromkeys([*r.state.completed_steps, step]))
        if r.interaction:
            completed = [name for name in STEPS if name in completed]
        StateMachine(r).update(completed_steps=completed)
        log_execution(workflow_id=r.state.request_id, trip_id=r.state.trip_id,
            step=step, event_type='artifact.saved', phase='completed', result={
                'component': step, 'source': 'code: LangGraphOrchestrator._save',
                'artifact_field': ref, 'artifact_id': getattr(r.state.artifacts, ref) if ref else None,
                'output': value})

    def _attempt(self, r, result, violations):
        p = r.solver_input or r.outputs["planning_input_builder"]
        StateMachine(r).update(attempts=[*r.attempts, Attempt(
            attempt=len(r.attempts) + 1, step=r.state.current_step,
            random_seed=p.solver_config.random_seed, time_limit_seconds=p.solver_config.time_limit_seconds,
            result=result, violations=violations, itinerary_id=r.state.artifacts.itinerary_id,
            validation_result_id=r.state.artifacts.validation_result_id)])

    @staticmethod
    def _validator_replan_target(rules):
        if rules == {"price_integrity"}:
            return "budget_module"
        if rules & {"budget", "price_integrity", "must_visit"}:
            return "place_agent"
        if rules & {"input_integrity", "day_start_window", "day_end_window", "meal_window"}:
            return "constraint_planner"
        return "planning_engine"

    @staticmethod
    def _infeasibility_route(itinerary):
        reasons = {detail.split(":", 1)[0] for detail in itinerary.diagnostics.unsatisfied_constraints}
        for code in ("activity_count_conflict", "visit_capacity_conflict", "visit_time_conflict", "budget_conflict",
                     "must_visit_unavailable", "routing_unavailable"):
            if code in reasons:
                return code, None
        for code in ("meal_provider_missing", "feature_provider_missing", "interest_provider_missing",
                     "hotel_unavailable", "candidate_shortage"):
            if code in reasons:
                return code, "place_agent"
        if "price_provider_missing" in reasons:
            return "price_provider_missing", "budget_module"
        return "solver_infeasible", None

    def _keep_best(self, run, accepted):
        """Save this valid itinerary, or put the saved one back if this one is not better."""
        from ai.planning.quality import itinerary_rank

        interaction = run.interaction
        if run._best is not None and (interaction is None or interaction.input_revision == run._best.input_revision):
            before, after = (itinerary_rank(item, run.solver_input) for item in (
                run._best.outputs["planning_engine"], run.outputs["planning_engine"]))
            better = after is not None and (before is None or after > before)
            log_execution(step="validator", event_type="workflow.replan", phase="compared",
                          result={"before": before, "after": after, "kept": "new" if better else "previous"})
            if not better:
                self._restore_best(run)
                return
        run._best = SavedPlan(
            outputs=dict(run.outputs), artifacts=run.state.artifacts.model_dump(),
            completed_steps=list(run.state.completed_steps), errors=list(run.errors), solver_input=run.solver_input,
            recommendation_report=run.recommendation_report, accepted=accepted,
            aliases=dict(interaction.aliases) if interaction else None,
            input_revision=interaction.input_revision if interaction else None)

    def _restore_best(self, run):
        """Reactivate the saved itinerary with its own artifacts. Counters, charges and history stay."""
        best = run._best
        if best is None or run.interaction and run.interaction.input_revision != best.input_revision:
            return False
        run.outputs = deepcopy(best.outputs)
        run.solver_input = best.solver_input.model_copy(deep=True)
        run.recommendation_report = best.recommendation_report
        run.final_result = run.explanation = run.planning_outcome = run.planning_failure_code = None
        run.route_provider = run.route_reason = run.stop_reason = None
        if run.interaction:
            run.interaction.pending_search = None
            run.interaction.aliases = dict(best.aliases)
            run.interaction.phase = "HANDOFF_READY"
        StateMachine(run).update(
            artifacts=best.artifacts, completed_steps=best.completed_steps, errors=best.errors, current_step="validator",
            status="validating", pending_questions=[], pending_fields=[])
        run.history.append({"event": "best_itinerary_restored",
                            "itinerary_id": str(run.state.artifacts.itinerary_id), "accepted": best.accepted})
        return True

    def _publish(self, run):
        StateMachine(run).update(current_step="explainer")
        self._save(run, "explainer", render_itinerary(
            run.outputs["planning_input_builder"], run.solver_input, run.outputs["planning_engine"]))
        self._outcome(run, "explainer", run.outputs["explainer"])
        run.planning_outcome = "completed"

    def _schedule_improvement(self, run, state):
        """Send the saved itinerary's shortfalls back to one stage that can change them."""
        from ai.planning.quality import replan_stages

        best, deadline = run._best, state["handoff_deadline"]
        if best.accepted and run.edit is not None:
            return False  # An edit keeps the rest of the accepted itinerary as it is.
        seconds = run.solver_input.solver_config.time_limit_seconds + IMPROVEMENT_RESERVE_SECONDS
        if best.accepted and deadline is not None and deadline - asyncio.get_running_loop().time() < seconds:
            return False
        for stage, reasons in replan_stages(run.outputs["validator"]):
            if stage in run._replanned:
                continue
            if stage == "place_agent":
                if not (run.interaction and getattr(self.components.place_agent, "supplemental_capabilities", None)):
                    continue
                _, _, opportunities, _, _ = self._interaction_inputs(run, solver_replan=True)
                if not any(item.supported and item.work_key not in run.interaction.closed_work_keys
                           for item in opportunities):
                    continue
            elif run.edit is not None:
                continue
            if self._schedule_chat_replan(run, state, stage, "quality:" + ",".join(reasons)):
                return True
        return False

    def _stop_chat_planning(self, run, outcome, code=None):
        if self._restore_best(run):
            accepted, run._best = run._best.accepted, None
            if accepted:
                self._publish(run)
                return
            outcome, code = "infeasible", "meal_coverage_incomplete"
        handoff = run.outputs.get("planning_input_builder")
        if code == "meal_coverage_incomplete" and isinstance(handoff, PlanningHandoff):
            validation = run.outputs.get("validator")
            missing = [item for item in validation.warnings if item.rule == "meal_coverage"] if validation else []
            if missing:
                self._ask_about_missing_meals(run, handoff.request, missing)
                return
        slots = []
        if code == "meal_provider_missing" and isinstance(handoff, PlanningHandoff) and run.solver_input is not None:
            from ai.planning.preflight import meals_needing_repeats

            slots = meals_needing_repeats(run.solver_input)
        if slots:
            self._ask_about_missing_meals(run, handoff.request, [Finding(
                type="meal_coverage_warning", rule="meal_coverage", severity="soft", message=f"No restaurant left for {role}",
                day=day, actual=role, expected="repeat_not_allowed") for day, role in slots])
            return
        explanation = PLANNING_FAILURE_MESSAGES.get(code, PLANNING_MESSAGES[outcome])
        itinerary = run.outputs.get("planning_engine")
        if code == "meal_provider_missing" and isinstance(handoff, PlanningHandoff) and itinerary:
            days = {day.day: day for day in handoff.time_constraints.days}
            if any(unpriced_meal_provider(handoff.budget_evaluation, days[day], role, set(handoff.avoid_place_ids))
                   for day, role in missing_meal_slots(itinerary.diagnostics.unsatisfied_constraints)):
                explanation = PLANNING_FAILURE_MESSAGES["meal_price_missing"]
        run.planning_failure_code = code or {
            "blocked": "planning_input_blocked", "timeout": "planning_deadline",
            "infeasible": "solver_infeasible", "validation_failed": "validation_rejected",
            "error": "solver_error", "shared_purchase_unsupported": "shared_purchase_unsupported",
            "boat_transit_unsupported": "boat_transit_unsupported",
        }[outcome]
        if isinstance(handoff, PlanningHandoff):
            run.planning_outcome = outcome
            if outcome == "blocked" and code is None:
                codes = {item.split(":", 1)[0] for item in (*handoff.blockers, *handoff.engine_blockers)}
                if codes & {"price_limit_unmet", "must_visit_price_unknown", "required_hotel_unmodelable"}:
                    run.planning_failure_code = "price_evidence_missing"
                    explanation = "Chưa có dữ liệu giá đáp ứng điều kiện chi phí của chuyến đi."
                elif codes & {"time_demand_constraints_unmet", "meal_service_unavailable", "must_visit_unavailable"}:
                    explanation = "Khung giờ hiện tại chưa đáp ứng các hoạt động hoặc bữa ăn được yêu cầu."
                elif codes & {"no_candidates", "no_modelable_hotel", "missing_candidates_for_role"}:
                    run.planning_failure_code = "candidate_shortage"
                    explanation = "Danh mục chưa có đủ địa điểm phù hợp với các yêu cầu của chuyến đi."
                if unresolved := handoff.unresolved_must_visit:
                    explanation = f"Chưa xác định được địa điểm trong danh mục: {', '.join(unresolved)}."
        names = ({item.place_id: item.candidate.name for item in handoff.budget_evaluation.places}
                 if isinstance(handoff, PlanningHandoff) else {})
        if run.edit is not None:  # A replaced venue has left the new candidate pool.
            names = {place.place_id: place.name for place in accepted_itinerary(run)[1]} | names
        run.explanation = conflict_explanation(run.solver_input, itinerary, names) or explanation
        StateMachine(run).update(status="awaiting_relaxation")
        if (outcome not in {"blocked", "infeasible"} or not isinstance(handoff, PlanningHandoff)
                or run.state.destination_episode is None
                or run.state.clarification_round >= run.state.max_clarification_rounds):
            return
        unavailable_ids = {key for item in handoff.budget_evaluation.diagnostics
                           if item.code == "MUST_VISIT_UNAVAILABLE" for key in item.place_ids}
        unavailable = {ref for ref, key in handoff.must_visit_resolutions.items() if key in unavailable_ids}
        current = handoff.request.destination.must_visit
        proposed = [ref for ref in current if ref not in unavailable]
        if proposed != current:
            names = ", ".join(ref for ref in current if ref in unavailable)
            self._issue_constraint_proposal(
                run, handoff.request, {"destination.must_visit": current}, {"destination.must_visit": proposed},
                "replan_unavailable_must_visit",
                f"{names} không đáp ứng điều kiện thời gian hoặc lưu trú của chuyến đi. "
                "Bạn có đồng ý bỏ các điểm này khỏi danh sách bắt buộc không? Trả lời Có hoặc Không.",
            )

    def _ask_about_missing_meals(self, run, request, missing):
        repeats = [item for item in missing if item.expected == "repeat_not_allowed"]
        labels = {"breakfast": "bữa sáng", "lunch": "bữa trưa", "dinner": "bữa tối"}
        reasons = {"no_eligible_provider": "không có quán phù hợp khung giờ này",
                   "repeat_not_allowed": "không còn quán khác phù hợp giờ mở cửa và ngân sách",
                   "price_missing": "có quán phù hợp khung giờ nhưng thiếu giá",
                   "combination_not_found": "chưa ghép được với tuyến, thời gian và ngân sách"}
        handoff = run.outputs.get("planning_input_builder")
        evaluation = handoff.budget_evaluation if isinstance(handoff, PlanningHandoff) else None
        days = {day.day: day for day in handoff.time_constraints.days} if evaluation else {}

        def reason(item):
            if (item.expected == "no_eligible_provider" and item.day in days
                    and unpriced_meal_provider(evaluation, days[item.day], item.actual, set(handoff.avoid_place_ids))):
                return reasons["price_missing"]
            return reasons[item.expected]

        slots = "; ".join(f"{labels[item.actual]} ngày {item.day} ({reason(item)})" for item in missing)
        run.planning_failure_code = "meal_coverage_incomplete"
        run.planning_outcome = "blocked"
        run.explanation = f"Chưa xếp được {slots}." + (
            "" if run.edit else " Bạn có đồng ý ăn lại một số quán ở ngày khác không? Nếu không, bạn có thể bỏ các bữa này "
            "hoặc tăng ngân sách." if repeats else " Bạn có đồng ý lập lịch bỏ qua các bữa này không?")
        StateMachine(run).update(status="awaiting_relaxation")
        if run.state.clarification_round < run.state.max_clarification_rounds:
            if repeats:
                self._issue_constraint_proposal(
                    run, request, {"allow_restaurant_repeats": False}, {"allow_restaurant_repeats": True},
                    "restaurant_repeat_required", run.explanation)
                return
            current = request.model_dump(mode="json").get("omitted_meals")
            proposed = [*(current or []), *({"role": item.actual, "day": item.day} for item in missing)]
            self._issue_constraint_proposal(run, request, {"omitted_meals": current}, {"omitted_meals": proposed},
                                            "meal_coverage_incomplete", run.explanation)

    def _schedule_chat_replan(self, run, state, target, reason):
        deadline = state["handoff_deadline"]
        if (run.repair_rounds >= min(MAX_CHAT_REPLANS, self.limits.max_repair_rounds)
                or (deadline is not None and deadline - asyncio.get_running_loop().time() < 1)
                or run.transitions - run.turn_start_transitions >= self.limits.max_transitions
                or (target != "planning_engine" and run.revisions >= self.limits.max_revisions)
                or (target == "planning_engine" and run.retries >= self.limits.max_retries)
                or (target == "place_agent" and len(run.outputs["place_agent"]) >= self.limits.max_candidates)):
            return False
        run.repair_rounds += 1
        run._replanned.add(target)
        run.route_provider, run.route_reason = target, reason
        return True

    async def _chat_handoff(self, state):
        run = state["run"].model_copy(deep=True)
        run.transitions += 1
        if run.interaction:
            handoff = run.outputs["planning_input_builder"]
            run.interaction.phase = ("HANDOFF_READY" if handoff.readiness in {"READY", "READY_WITH_WARNINGS"}
                                     else "HANDOFF_BLOCKED")
        retry_engine = run.route_provider == "planning_engine"
        run.route_provider = run.route_reason = None
        outcome, signature = await self._finish_handoff(run, state, retry_engine=retry_engine)
        return {"run": run, "replan_outcome": outcome, "last_solve_signature": signature,
                "replan_failure_code": run.planning_failure_code if outcome else None}

    @traced("handoff_planning")
    async def _finish_handoff(self, run, state, *, retry_engine):
        """Solve and validate one handoff, then return control to the graph."""
        from ai.planning.configuration import chat_optimization, chat_solver_config
        from ai.planning.engine import CPSATPlanningEngine
        from ai.planning.handoff_adapter import build_planning_input
        from ai.planning.validator import ItineraryValidator

        sm = StateMachine(run)
        handoff = run.outputs["planning_input_builder"]
        signature = state.get("last_solve_signature")
        previous_outcome = state.get("replan_outcome")

        def stop(outcome, target=None, reason=None, *, code=None):
            if not target or not self._schedule_chat_replan(run, state, target, reason):
                self._stop_chat_planning(run, outcome, code)
                return None, signature
            run.planning_failure_code = code
            return outcome, signature

        if unresolved_room_booking(handoff.request):
            stop("blocked")
            run.explanation = ROOM_BOOKING_QUESTION
            return None, signature

        unsupported = {item.place_id: item.reason_code for item in handoff.shared_purchase_exclusions if item.required}
        if unsupported:
            code = next(iter(unsupported.values()))
            stop(code)
            run.explanation = " ".join(
                f"{', '.join(names)}: {PLANNING_MESSAGES[reason]}" for reason in dict.fromkeys(unsupported.values())
                if (names := [item.candidate.name for item in handoff.budget_evaluation.places
                              if unsupported.get(item.place_id) == reason]))
            request = handoff.request
            field = "destination.must_visit"
            current = request.destination.must_visit
            proposed = [ref for ref in current if handoff.must_visit_resolutions.get(ref) not in unsupported]
            if proposed != current and run.state.clarification_round < run.state.max_clarification_rounds:
                self._issue_constraint_proposal(
                    run, request, {field: current}, {field: proposed}, code,
                    run.explanation + " Bạn có đồng ý bỏ các điểm này khỏi danh sách bắt buộc không? "
                    "Trả lời Có, Không, hoặc gửi danh sách điểm bắt buộc mới.",
                )
            return None, signature
        cost = handoff.budget_evaluation.required_cost
        if "must_visit_minimum_above_allowed_budget" in handoff.conflicts and confirmed_overrun(cost):
            run.planning_outcome = "blocked"
            run.planning_failure_code = "budget_conflict"
            run.explanation = "Ngân sách hiện tại thấp hơn chi phí tối thiểu đã xác nhận của các điểm bắt buộc."
            sm.update(status="awaiting_relaxation")
            request = handoff.request
            amount = request.budget.amount
            # The assessment uses the same group/person basis as the requested VND amount.
            if (amount is not None and request.budget.currency == "VND" and cost.budget_vnd == amount
                    and run.state.destination_episode is not None
                    and run.state.clarification_round < run.state.max_clarification_rounds):
                minimum = ceil(cost.confirmed_min_vnd)
                formatted = f"{minimum:,}".replace(",", ".")
                self._issue_constraint_proposal(
                    run, request, {"budget.amount": amount}, {"budget.amount": minimum}, "replan_required_budget",
                    f"Chi phí tối thiểu đã xác nhận của các điểm bắt buộc là {formatted} VND "
                    f"{'cho cả nhóm' if cost.basis == 'GROUP' else 'mỗi người'}. "
                    "Bạn có đồng ý nâng ngân sách lên mức này không? Trả lời Có hoặc Không.",
                )
            return None, signature
        if "must_visit_avoid_conflict" in {code.split(":", 1)[0] for code in handoff.conflicts}:
            return stop("blocked")
        if "time_demand_constraints_unmet" in handoff.blockers:
            return stop("blocked", "constraint_planner", "handoff_time_demand")
        if any(code.split(":", 1)[0] in {
                "no_candidates", "no_modelable_hotel", "price_limit_unmet", "meal_service_unavailable",
                "unresolved_must_visit", "must_visit_price_unknown", "missing_candidates_for_role",
                "insufficient_candidate_coverage", "must_visit_unavailable",
        } for code in (*handoff.blockers, *handoff.conflicts, *handoff.engine_blockers)):
            return stop("blocked", "place_agent", "handoff_candidate_shortage")
        if handoff.readiness not in {"READY", "READY_WITH_WARNINGS"}:
            return stop("blocked")
        report_planning_stage('building_itinerary', handoff.request)
        deadline = state["handoff_deadline"]
        config = chat_solver_config()
        if deadline is not None:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining < 1:
                return stop("timeout")
            config.time_limit_seconds = int(min(config.time_limit_seconds, remaining))
        if retry_engine:
            config.random_seed = run.solver_input.solver_config.random_seed + 1
            run.retries += 1
            sm.update(retry_count=run.retries)
        try:
            if retry_engine:
                solver_input = run.solver_input.model_copy(update={"solver_config": config}, deep=True)
            else:
                weights, optimization = chat_optimization(handoff.request.budget)
                provider = (
                    self.routing_provider_factory(selected_transport(handoff.request.preferences.transport_modes) or "")
                    if self.routing_provider_factory else None
                )
                async with asyncio.timeout_at(deadline):
                    solver_input = await asyncio.to_thread(
                        build_planning_input, handoff, weights=weights, optimization=optimization,
                        solver_config=config, evaluation_artifact_id=run.state.artifacts.costed_candidates_id,
                        routing_provider=provider,
                    )
                if run.edit is not None:
                    solver_input = apply_baseline(run, solver_input, handoff)
        except TimeoutError:
            return stop("timeout", code="adaptation_deadline")
        except Exception as exc:
            log_execution(step="planning_input_builder", event_type="handoff.adaptation", phase="failed", error=exc,
                          result={"error_code": exc.code} if isinstance(exc, ApplicationError) else None)
            if isinstance(exc, ApplicationError):
                if exc.code in {"planning_input_inconsistent", "invalid_activity_taxonomy"}:
                    return stop("error", code=exc.code)
                if exc.code in {"required_place_unmodelable", "group_budget_unavailable"}:
                    return stop("blocked", "budget_module", exc.code, code=exc.code)
                if exc.code in {"place_feature_unverified", "lodging_unmodelable", "lodging_requirement_unverified"}:
                    return stop("blocked", "place_agent", exc.code, code=exc.code)
                stop(exc.code if exc.code in UNSCHEDULABLE_SERVICES else "blocked",
                     code=exc.code)
                if run.planning_outcome == "completed":
                    return None, signature  # The refresh failed, so the saved itinerary was published.
                if (exc.code.startswith("road_rout")
                        or exc.code in {"required_routing_coordinates_unavailable", "kept_part_unavailable"}):
                    run.explanation = exc.message
                if exc.code == ROOM_CLARIFICATION:
                    run.explanation = ROOM_BOOKING_QUESTION
            else:
                stop("error", code="adaptation_exception")
            return None, signature
        comparable = solver_input.model_dump(exclude={
            "solver_config": True, "price_snapshots": {"__all__": {"evaluation_artifact_id"}},
        })
        new_signature = fingerprint(comparable)
        if not retry_engine and new_signature == signature:
            return stop(previous_outcome, code=state.get("replan_failure_code"))
        signature = new_signature
        if deadline is not None:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining < 1:
                return stop("timeout")
            solver_input.solver_config.time_limit_seconds = int(min(config.time_limit_seconds, remaining))
        self._invalidate(run, "planning_engine")
        run.solver_input = solver_input
        log_execution(step="planning_input_builder", event_type="handoff.adaptation", phase="completed",
                      input={"handoff_id": run.state.artifacts.planning_input_id}, output=run.solver_input)
        run.notice = "Chat uses CP-SAT to search and independent validation to accept an itinerary."

        sm.update(current_step="planning_engine", status="planning")
        search_deadline = None if deadline is None else monotonic() + (
            deadline - asyncio.get_running_loop().time() - .5)
        try:
            async with asyncio.timeout_at(deadline):
                itinerary = await CPSATPlanningEngine().plan(run.solver_input, search_deadline=search_deadline)
            itinerary = Itinerary.model_validate(itinerary.model_dump())
            if itinerary.trip_id != run.state.trip_id:
                raise ValueError("itinerary trip differs from the current workflow")
        except TimeoutError:
            self._attempt(run, "error", ["solver_deadline"])
            return stop("timeout", code="solver_deadline")
        except Exception as exc:
            log_execution(step="planning_engine", event_type="handoff.solve", phase="failed", error=exc)
            self._attempt(run, "error", ["solver_exception"])
            return stop("error", code="solver_exception")
        if itinerary.status != "feasible":
            self._save(run, "planning_engine", itinerary)
            result = "infeasible" if itinerary.status in {"infeasible", "partial"} else "error"
            self._attempt(run, result, itinerary.diagnostics.unsatisfied_constraints)
            if itinerary.diagnostics.native_solver_status == "UNKNOWN":
                return stop("timeout", "planning_engine", "solver_search_timeout", code="solver_search_timeout")
            if itinerary.diagnostics.native_solver_status == "MODEL_INVALID":
                return stop("error", code="solver_model_invalid")
            if itinerary.status in {"infeasible", "partial"}:
                code, target = self._infeasibility_route(itinerary)
                return stop("infeasible", target, code, code=code)
            return stop(result)

        sm.update(current_step="validator", status="validating")
        report_planning_stage('checking_itinerary', handoff.request)
        try:
            started = monotonic()
            async with asyncio.timeout_at(deadline):
                validation = await ItineraryValidator().validate(itinerary, run.solver_input)
            validation = ValidationResult.model_validate(validation.model_dump())
            if validation.trip_id != run.state.trip_id:
                raise ValueError("validation trip differs from the current workflow")
            if validation.is_valid and not validation.covers_required_conditions(run.solver_input):
                raise ValueError("Validation is missing mandatory requirement coverage")
            log_execution(step="validator", event_type="planning.validation_timing", phase="completed",
                          result={"seconds": monotonic() - started})
        except TimeoutError:
            log_execution(step="validator", event_type="handoff.validation", phase="timeout", input=itinerary)
            self._attempt(run, "error", ["validator_deadline"])
            return stop("timeout", code="validator_deadline")
        except Exception as exc:
            log_execution(step="validator", event_type="handoff.validation", phase="failed", input=itinerary, error=exc)
            self._attempt(run, "error", ["validator_exception"])
            return stop("error", code="validator_exception")
        accepted = validation.is_valid and validation.suggested_action == "accept"
        self._save(run, "planning_engine", itinerary)
        self._save(run, "validator", validation)
        incomplete = validation.is_valid and any(item.rule == "meal_coverage" for item in validation.warnings)
        if accepted or incomplete:
            self._attempt(run, "infeasible" if incomplete else "accepted", ["meal_coverage_incomplete"] if incomplete else [])
            self._keep_best(run, not incomplete)
            if self._schedule_improvement(run, state):
                # The stop outcome only shows if the saved itinerary can no longer be used.
                run.planning_failure_code = None if run._best.accepted else "meal_coverage_incomplete"
                return "infeasible", signature
            self._stop_chat_planning(run, "infeasible", "meal_coverage_incomplete")
            return None, signature
        self._attempt(run, "hard_violation", [finding.rule for finding in validation.violations])
        rules = {finding.rule for finding in validation.violations}
        time_rules = {"day_start_window", "day_end_window", "meal_window"}
        repairable_rules = {"budget", "price_integrity", *time_rules}
        if validation.suggested_action == "replan" or (
                validation.suggested_action == "fail" and rules and rules <= repairable_rules):
            target = self._validator_replan_target(rules)
            return stop("validation_failed", target, "validator_replan:" + ",".join(sorted(rules)),
                        code="validation_rejected")
        return stop("validation_failed")

    def _node(self, step):
        @traced(step, metadata=lambda state: {'execution_mode': state['run'].mode})
        async def invoke(state):
            trip_request = state['run'].outputs.get('request_parser')
            if step == 'place_agent':
                report_planning_stage('finding_places', trip_request)
            elif step == 'budget_module':
                report_planning_stage('estimating_budget', trip_request)
            elif step == 'planning_input_builder':
                report_planning_stage('building_itinerary', trip_request)
            r = state["run"].model_copy(deep=True)
            sm = StateMachine(r)
            rerun = bool(r.visits.get(step))
            r.transitions += 1
            r.revisions += int(rerun)
            r.visits[step] = r.visits.get(step, 0) + 1
            reason = r.route_reason
            replan_outcome = state.get("replan_outcome")
            refreshing = replan_outcome and state["run"].route_provider == step
            replan_places = refreshing and step == "place_agent"
            r.route_provider = r.route_reason = None
            refs_before = r.state.artifacts.model_dump(mode="json")
            if step == 'request_parser' and r.interaction:
                removed = []
            else:
                preserve_destination = (
                    step == 'request_parser' and state.get('destination_action', 'none') == 'none'
                    and 'destination_agent' in r.outputs
                    and self._has_resolved_destination(r, state['request']))
                removed = self._invalidate(r, 'constraint_planner' if preserve_destination else step)
            sm.update(current_step=step, status="parsing" if step == "request_parser" else
                      "validating" if step in {"validator", "explainer"} else "planning")
            event = dict(event="node", step=step, visit=r.visits[step], reason=reason,
                         invalidated=removed, dependency_refs=refs_before,
                         refs_before=r.state.artifacts.model_dump(mode="json"))
            r.history.append(event)
            log_execution(run_id=r.state.request_id, trip_id=r.state.trip_id, step=step,
                event_type='workflow.node', phase='started', result={
                    'visit': r.visits[step], 'rerun': rerun, 'route_reason': reason,
                    'invalidated_steps': removed, 'state_before': state['run'].state,
                    'state_after_invalidation': r.state, 'dependency_refs': refs_before})
            try:
                declined_proposal = None
                if step == "planning_engine" and rerun:
                    r.retries += 1
                    sm.update(retry_count=r.retries)
                    data = r.outputs["planning_input_builder"].model_dump()
                    data["solver_config"]["random_seed"] = max(
                        data["solver_config"]["random_seed"],
                        r.last_random_seed + 1 if r.last_random_seed is not None else data["solver_config"]["random_seed"] + 1)
                    self._invalidate(r, "planning_input_builder")
                    self._save(r, "planning_input_builder", TypeAdapter(OUTPUTS[5]).validate_python(data))
                if step == "planning_engine":
                    r.last_random_seed = r.outputs["planning_input_builder"].solver_config.random_seed
                token = execution_identity.set({"request_id": str(r.state.request_id), "trip_id": str(r.state.trip_id),
                                                "metadata": {"step": step, "visit": r.visits[step]}})
                try:
                    if replan_outcome:
                        deadline = asyncio.timeout_at(state["handoff_deadline"])
                        try:
                            async with deadline:
                                raw = await self._call(step, r, state)
                        except TimeoutError as exc:
                            if not deadline.expired():
                                raise
                            log_execution(step=step, event_type="workflow.replan", phase="failed", error=exc)
                            timed_out = state["run"].model_copy(deep=True)
                            timed_out.route_provider = None
                            self._stop_chat_planning(timed_out, "timeout")
                            return {"run": timed_out}
                    else:
                        raw = await self._call(step, r, state)
                finally:
                    execution_identity.reset(token)
                if step == "place_agent" and (r.interaction or replan_places):
                    from ai.agents.recommendation.agent import initial_recommendation

                    result = (InitialRecommendationResult.model_validate(raw) if isinstance(raw, (dict, BaseModel))
                              else initial_recommendation(raw))
                    if r.interaction:
                        r.interaction.recommendation_issues = result.issues
                    r.recommendation_report = result.report
                    raw = result.places
                if step == "place_agent" and hasattr(raw, "report"):
                    r.recommendation_report = raw.report
                    if getattr(self.components.place_agent, 'catalog', None) is not None:
                        r.mode = "catalog_place_recommendation"
                        r.notice = "Place recommendations use PostgreSQL."
                    else:
                        r.mode = "google_places_recommendation"
                        r.notice = "Place recommendations use Google Places."
                raw = (raw.model_dump() if isinstance(raw, BaseModel) else
                       [v.model_dump() if isinstance(v, BaseModel) else v for v in raw]
                       if isinstance(raw, list) else raw)
                output_type = OUTPUTS[STEPS.index(step)]
                if step == 'budget_module' and self.budget_agent is not None:
                    output_type = BudgetEvaluation
                elif step == 'planning_input_builder' and isinstance(r.outputs.get('budget_module'), BudgetEvaluation):
                    output_type = PlanningHandoff
                adapter = TypeAdapter(output_type)
                log_execution(run_id=r.state.request_id, trip_id=r.state.trip_id, step=step,
                    event_type='workflow.validation', phase='started',
                    input={'node': step, 'raw_output': raw,
                           'output_schema': adapter.json_schema()})
                with trace_span('validation'):
                    value = adapter.validate_python(raw, strict=step == "explainer")
                log_execution(run_id=r.state.request_id, trip_id=r.state.trip_id, step=step,
                    event_type='workflow.validation', phase='succeeded',
                    input={'node': step, 'raw_output': raw}, output={'validated_output': value})
                if step in {"planning_input_builder", "planning_engine", "validator"} and value.trip_id != r.state.trip_id:
                    raise ApplicationError("planning_input_inconsistent", "Trip IDs differ")
                if step == 'request_parser':
                    if state.get('previous_request') is not None:
                        value = value.preserve_answers(state['previous_request'])
                    question = next((q for q in r.pending_questions if q.status == 'open'), None)
                    if question is not None:
                        value, answer = accept_answer(state['previous_request'], value, question,
                            state['answer_raw'], state.get('answer'), allow_asked_time_edit=r.interaction is not None,
                            destination_action=state.get('destination_action', 'none'),
                            user_changed_fields=state.get('user_changed_fields', ()))
                        if question.constraint_proposal and answer.constraint_confirmed is False:
                            declined_proposal = question.constraint_proposal.reason
                        if self.persistence:
                            self.persistence.answer_question(r, answer)
                        r.answers_history.append(answer)
                        if answer.selected_option_id:
                            r.selection_question = question.model_copy(deep=True)
                        sm.update(pending_questions=[], pending_fields=[])
                    value = self._prepare_destination_turn(r, value, state)
                    self._update_episode_policy(r, value)
                    fields = list(dict.fromkeys([*TRIP_COLLECTION_FIELDS, *r.trip_request_fields,
                        *(p for p in value.missing_fields if not p.startswith('destination.')
                          and p not in r.destination_info_fields)]))
                    if self.execute_handoff:
                        fields = [path for path in fields if path != "preferences.transport_modes"]
                    if r.itinerary_requested and fields and self._has_resolved_destination(r, value):
                        try:
                            value = apply_trip_defaults(value, [QuestionSpec('trip_request', tuple(fields))],
                                policy=self.clarification_policy,
                                exhausted=r.state.clarification_round >= r.state.max_clarification_rounds,
                                question_open=any(q.status == 'open' for q in r.pending_questions))
                        except ApplicationError:
                            # Keep the user's latest decisions even if planning cannot proceed.
                            if r.interaction and step in r.outputs:
                                self._apply_request_edit(r, value)
                            else:
                                self._save(r, step, value)
                            raise
                if step == 'destination_agent':
                    value = self._destination_selection(r, value)
                if step == "constraint_planner" and r.interaction and not value.meal_requirements:
                    value = clip_time_constraints(r.outputs["request_parser"], value)
                if refreshing:
                    prior = state["run"]
                    if replan_places:
                        pool = prior.outputs[step]
                        must_ids = {item.place_id for item in prior.outputs["budget_module"].places if item.must_visit}
                        aliases = prior.interaction.aliases if prior.interaction else None
                        merged = merge_candidates(pool, value, max_pool=self.limits.max_candidates,
                            max_new=self.limits.max_candidates - len(pool), must_ids=must_ids,
                            avoid_refs=r.outputs["request_parser"].destination.avoid_places, aliases=aliases)
                        progressed = bool(merged.added_ids)
                        value = merged.candidates
                        if r.interaction:
                            r.interaction.aliases = merged.aliases
                    else:
                        progressed = value != prior.outputs[step]
                    if not progressed:
                        unchanged = prior.model_copy(deep=True)
                        unchanged.transitions, unchanged.revisions, unchanged.visits = r.transitions, r.revisions, r.visits
                        unchanged.route_provider = None
                        unchanged.route_reason = "replan_no_progress"
                        event = dict(event="replan_no_progress", step=step, reason=reason)
                        unchanged.history.append(event)
                        log_execution(step=step, event_type="workflow.replan", phase="completed", result=event)
                        self._stop_chat_planning(unchanged, replan_outcome, state.get("replan_failure_code"))
                        return {"run": unchanged}
                elif step == "place_agent" and r.edit is not None:
                    value = with_accepted_places(r, value, max_pool=self.limits.max_candidates)
                if step == "budget_module" and r.interaction:
                    facts = r.interaction.budget_facts
                    active = self._budget_input(r, r.outputs).price_selections
                    stale = discard_stale_price_facts(facts, value, active) if active else []
                    if stale:
                        r.interaction.input_revision += 1
                        r.interaction.decision = None
                        r.history.append({"event": "price_facts_expired", "places": stale})
                        return {"run": r}
                log_transformation(raw, value, component=step,
                    source='code: output validation and node processing')
                if step == "request_parser" and r.interaction and step in r.outputs:
                    self._apply_request_edit(r, value)
                    value = r.outputs[step]
                else:
                    self._save(r, step, value)
                if step == 'destination_agent' and value.selection_status == 'selected':
                    # Preserve source-aware facts in old snapshots without invoking a model.
                    r.destination_confirmation = render_confirmation(r.outputs['request_parser'], value,
                        itinerary_requested=r.itinerary_requested)
                    r.history.append(dict(event='destination_confirmation',
                        source=value.destination_source, message=r.destination_confirmation))
                if declined_proposal in UNSCHEDULABLE_SERVICES:
                    r.planning_outcome = declined_proposal
                    r.explanation = PLANNING_MESSAGES[declined_proposal]
                    sm.update(status="awaiting_relaxation")
                elif declined_proposal == "transport_budget_out_of_scope":  # Issued by checkpoints saved earlier.
                    r.explanation = ("Mình đã giữ ngân sách bạn yêu cầu. Lịch trình cần một ngân sách "
                                     "riêng cho lưu trú, ăn uống, tham quan và hoạt động để tiếp tục.")
                    sm.update(status='awaiting_relaxation')
                elif declined_proposal in {"replan_required_budget", "replan_unavailable_must_visit", "meal_coverage_incomplete",
                                           "restaurant_repeat_required"}:
                    r.explanation = "Mình đã giữ các ràng buộc hiện tại. Bạn có thể gửi yêu cầu khác để xếp lại lịch."
                    sm.update(status="awaiting_relaxation")
                else:
                    self._outcome(r, step, value)
                event["refs_after"] = r.state.artifacts.model_dump(mode="json")
            except InvalidAnswer as exc:
                # No accepted answer, no counter/default/final-resolve transition.
                r = state['run'].model_copy(deep=True)
                r.explanation = str(exc)
                StateMachine(r).update(status='clarifying')
                event['exception'] = {'type': 'InvalidAnswer', 'handling': 'restore_clarifying'}
                log_execution(run_id=r.state.request_id, trip_id=r.state.trip_id, step=step,
                    event_type='workflow.validation', phase='failed', error=exc,
                    input={'node': step, 'state': state})
            except SQLAlchemyError as exc:
                log_execution(run_id=r.state.request_id, trip_id=r.state.trip_id,
                    step=step, event_type='database.workflow', phase='failed',
                    input={'node': step, 'state': r.state}, error=exc)
                raise
            except DataRequirement as exc:
                # No arbitrary jumps or hidden continuations: provider must precede consumer.
                if exc.provider not in STEPS[:STEPS.index(step)]:
                    sm.fail(step, "invalid_dependency", "Provider must be an upstream module")
                else:
                    r.route_provider, r.route_reason = exc.provider, exc.reason
                    if exc.provider == 'destination_agent':
                        r.resolved_destination = None
                    r.exclude_place_ids = list(dict.fromkeys([*r.exclude_place_ids, *exc.exclude_place_ids]))
                    event["requirement"] = dict(provider=exc.provider, reason=exc.reason)
                log_execution(run_id=r.state.request_id, trip_id=r.state.trip_id, step=step,
                    event_type='workflow.data_requirement', phase='raised',
                    input={'node': step, 'state': r.state},
                    result={'provider': exc.provider, 'reason': exc.reason,
                            'exclude_place_ids': exc.exclude_place_ids})
            except ConstraintPlanningError as exc:
                event['exception'] = {'type': type(exc).__name__, 'code': exc.code,
                                      'message': exc.message, 'pending_fields': exc.pending_fields,
                                      'issues': exc.issues}
                log_execution(run_id=r.state.request_id, trip_id=r.state.trip_id, step=step,
                    event_type='workflow.constraint_error', phase='raised',
                    input={'node': step, 'state': r.state}, error=exc,
                    result={'code': exc.code, 'message': exc.message,
                            'pending_fields': exc.pending_fields, 'issues': exc.issues})
                fields = actionable_time_fields(r.outputs["request_parser"], exc.issues) if r.interaction else []
                if exc.issues and all(issue.meal_conflicts for issue in exc.issues):
                    self._ask_about_meal_times(r, exc)
                elif fields:
                    self._ask_planner(r, fields, issues=exc.issues)
                elif exc.pending_fields and all(i.code == "missing_required_field" for i in exc.issues):
                    StateMachine(r, self.persistence).clarify(
                        exc.pending_fields, request=r.outputs.get('request_parser'))
                elif all(i.code in {'missing_required_field', 'unknown_required_value'}
                         and all(path in TRIP_COLLECTION_FIELDS
                                 and not r.outputs['request_parser'].should_ask(path) for path in i.fields)
                         for i in exc.issues):
                    sm.cannot_plan(list(dict.fromkeys(path for i in exc.issues for path in i.fields)))
                else:
                    sm.fail(step, exc.code, exc.message)
            except Exception as exc:
                code = ("output_schema_invalid" if isinstance(exc, ValidationError)
                        else exc.code if isinstance(exc, ApplicationError)
                        else {"planning_engine": "solver_exception", "validator": "validator_exception"}.get(
                            step, "module_exception"))
                message = "Output failed Pydantic validation" if isinstance(exc, ValidationError) else exc.message if isinstance(exc, ApplicationError) else f"Module raised {type(exc).__name__}"
                if step in {"planning_engine", "validator"}:
                    r.planning_failure_code = code
                    self._attempt(r, "error", [code])
                if isinstance(exc, MissingTripData):
                    sm.cannot_plan(exc.fields)
                else:
                    sm.fail(step, code, message, getattr(exc, "retryable", False))
                event['exception'] = {'type': type(exc).__name__, 'code': code,
                                      'retryable': bool(getattr(exc, 'retryable', False))}
                log_execution(run_id=r.state.request_id, trip_id=r.state.trip_id, step=step,
                    event_type='workflow.validation', phase='failed', error=exc,
                    input={'node': step, 'state': state})
            log_execution(run_id=r.state.request_id, trip_id=r.state.trip_id, step=step,
                event_type='workflow.node', phase='completed',
                result={'status': r.state.status, 'visit': r.visits.get(step, 0),
                        'output': r.outputs.get(step), 'event': event, 'state_after': r.state,
                        'route_provider': r.route_provider, 'route_reason': r.route_reason},
                error='workflow_failed' if r.state.status == 'failed' else None)
            return {"run": r, 'destination_input_applied':
                state.get('destination_input_applied', False) or step == 'request_parser'}
        return invoke

    def _edit_dependency(self, run, request):
        outputs = run.outputs
        prior = outputs["request_parser"]
        destination = outputs.get("destination_agent")
        times = outputs.get("constraint_planner")
        if destination_projection(prior, destination) != destination_projection(request, destination):
            return "destination_agent"
        if planner_projection(prior, destination, self.defaults) != planner_projection(request, destination, self.defaults):
            return "constraint_planner"
        time_ref = run.state.artifacts.time_constraints_id
        lineage = run.interaction.lineage.get(time_ref)
        if lineage and lineage.dependency_signature != fingerprint(self._stage_projection(run, "constraint_planner")):
            return "constraint_planner"
        pool = outputs.get("place_agent")
        # Newly avoided venues only leave the pool, so the search results stay usable.
        searched = prior
        if (run.edit is not None and pool is not None
                and set(prior.destination.avoid_places) < set(request.destination.avoid_places)):
            searched = prior.model_copy(update={"destination": prior.destination.model_copy(
                update={"avoid_places": request.destination.avoid_places})})
        if recommendation_projection(searched, destination, times) != recommendation_projection(request, destination, times):
            return "place_agent"
        if pool is not None and request.visit_requirements and missing_visit_targets(request, pool):
            return "place_agent"
        facts = run.interaction.budget_facts
        if budget_projection(prior, destination, times, pool, facts) != budget_projection(request, destination, times, pool, facts):
            return "budget_module"
        return "planning_input_builder"

    def _apply_request_edit(self, run, proposed):
        prior = run.outputs["request_parser"]
        request = semantic_request(prior, proposed, retain_prompt=True)
        if prior == request:
            return
        invalidate = self._edit_dependency(run, request)
        if invalidate == "budget_module" and (prior.visit_requirements != request.visit_requirements
                                              or prior.allow_restaurant_repeats != request.allow_restaurant_repeats):
            # These only bind the solver and never reach the budget agent. Keep the prompt it was given.
            unchanged = request.model_copy(update={"meta": request.meta.model_copy(
                update={"raw_prompt": prior.meta.raw_prompt})})
            if self._edit_dependency(run, unchanged) == "planning_input_builder":
                request, invalidate = unchanged, "planning_input_builder"
        interaction = run.interaction
        interaction.input_revision = max(interaction.input_revision, run.highest_revision) + 1
        interaction.decision = None
        interaction.search_stop = None
        interaction.pending_search = None
        interaction.phase = "RUNNING"
        if invalidate == "destination_agent":
            interaction.budget_facts = type(interaction.budget_facts)()
            interaction.approved_subarea_ids = []
        self._invalidate(run, invalidate)
        self._save(run, "request_parser", request)

    async def _call(self, step, r, state):
        c, o = self.components, deepcopy(r.outputs)
        request = o.get("request_parser")
        destination, times = o.get("destination_agent"), o.get("constraint_planner")
        places = o.get("place_agent")
        def stage_input(component, arguments):
            log_execution(run_id=r.state.request_id, trip_id=r.state.trip_id, step=step,
                event_type='workflow.stage_input', phase='prepared',
                input={'component': component, 'arguments': arguments,
                       'workflow_state': r.state, 'prior_outputs': o})
        if step == "request_parser":
            incoming = state['request']
            if state.get('parsed_input'):
                stage_input('request_parser', {'structured_request': incoming,
                    'current_date': state['current_date'], 'parsed_input': True})
                return incoming
            question = next((q for q in r.pending_questions if q.status == 'open'), None)
            answer = state.get('answer')
            selected = answer.selected_option_id if answer else (
                state['answer_raw'].strip() if question and question.kind == 'destination_choice'
                and state['answer_raw'] and state['answer_raw'].strip() in {o.option_id for o in question.options}
                else None)
            if selected:
                incoming = option_request(incoming, question, selected)
            context = {"trip_request": incoming.model_dump(mode="json"), "answer_raw": state["answer_raw"],
                       'pending_question': question.model_dump(mode='json') if question else None}
            stage_input('request_parser', {'raw_prompt': incoming.meta.raw_prompt,
                'current_date': state['current_date'], 'context': context,
                'previous_request': state['previous_request']})
            return await c.request_parser.parse(incoming.meta.raw_prompt, current_date=state["current_date"],
                context=context,
                previous_request=state["previous_request"])
        if step == "destination_agent":
            if r.interaction and r.interaction.decision and (
                r.interaction.decision.reason_code == RouteReason.SCOPE_REVALIDATION
            ):
                previous = state["run"].outputs["destination_agent"]
                current = DestinationResult.model_validate(await c.destination_agent.select(request))
                binding = previous.selected_region
                refreshed = current.selected_region
                if (current.selection_status != "selected" or refreshed is None
                    or area_key(refreshed.city) != area_key(binding.city)
                    or (refreshed.country, refreshed.province) != (binding.country, binding.province)):
                    raise ApplicationError("destination_scope_changed", "Scope revalidation changed the bound destination")
                return current
            if self._has_resolved_destination(r, request):
                return r.resolved_destination.model_copy(deep=True)
            context = r.destination_conversation.model_dump(mode='json')
            context['can_ask_more'] = r.state.destination_round < r.state.max_destination_rounds
            select = c.destination_agent.select
            stage_input('destination_agent', {'request': request, 'context': context})
            if 'context' in signature(select).parameters:
                return await select(request, context=context)
            return await select(request)
        if step == "constraint_planner":
            updated = apply_trip_defaults(request,
                [QuestionSpec('trip_request', TRIP_COLLECTION_FIELDS)], policy=self.clarification_policy,
                exhausted=r.state.clarification_round >= r.state.max_clarification_rounds,
                question_open=False)
            if updated != request:
                self._save(r, 'request_parser', updated)
                request = updated
            stage_input('constraint_planner', {'request': request, 'destination': destination,
                'defaults': self.defaults})
            return await c.constraint_planner.build(request, destination, defaults=deepcopy(self.defaults))
        if step == "place_agent":
            expand = bool(state.get("replan_outcome") and state["run"].route_provider == step)
            excluded = list(r.exclude_place_ids)
            if expand:
                base = state["run"].outputs[step]
                must = {item.place_id for item in state["run"].outputs["budget_module"].places if item.must_visit}
                excluded.extend(place.place_id for place in base if place.place_id not in must)
            stage_input('place_agent', {'request': request, 'destination': destination,
                'time_constraints': times, 'max_candidates': r.candidate_limit, 'exclude_place_ids': excluded})
            find = ((getattr(c.place_agent, "find_initial", None) if r.interaction or expand else None)
                    or c.place_agent.find)
            return await find(request, destination, times, max_candidates=r.candidate_limit, exclude_place_ids=excluded)
        if step == "budget_module":
            if self.budget_agent is not None:
                data = self._budget_input(r, o)
                stage_input('agent_c', {'budget_input': data})
                return await self.budget_agent.evaluate(data)
            must = list(dict.fromkeys(p for p in resolve_places(request.destination.must_visit, places).values() if p))
            stage_input('budget_module', {'request': request, 'places': places,
                'must_visit_place_ids': must})
            return await c.budget_module.estimate(request, places, must_visit_place_ids=must)
        if step == "planning_input_builder":
            if isinstance(o['budget_module'], BudgetEvaluation):
                data = self._budget_input(r, o)
                stage_input('score_aggregation', {'budget_input': data, 'budget_evaluation': o['budget_module'],
                                                   'place_score_ceiling': self.place_score_ceiling,
                                                   'score_weights': self._score_weights(request)})
                lineage = None
                if r.interaction:
                    refs = r.state.artifacts
                    cost = r.interaction.lineage.get(refs.costed_candidates_id)
                    if cost is None or (
                        cost.dependency_signature != fingerprint(self._stage_projection(r, "budget_module"))
                        or cost.dependencies.destination_result_id != refs.destination_result_id
                        or cost.dependencies.time_constraints_id != refs.time_constraints_id
                        or cost.dependencies.candidates_id != refs.candidates_id
                    ):
                        raise ApplicationError("planning_input_inconsistent", "Handoff artifacts do not share active lineage")
                    lineage = HandoffLineage(workflow_id=r.state.request_id, input_revision=r.interaction.input_revision,
                                             refs=refs, stop_reason=r.interaction.decision.reason_code)
                return prepare_planning_handoff(r.state.trip_id, data, o['budget_module'],
                                                self.place_score_ceiling, self._score_weights(request), lineage=lineage)
            stage_input('planning_input_builder', {'trip_id': r.state.trip_id, 'request': request,
                'destination': destination, 'time_constraints': times, 'places': places,
                'budget': o['budget_module'], 'configuration': self.configuration})
            return await c.planning_input_builder.build(r.state.trip_id, request, destination, times, places, o["budget_module"], configuration=deepcopy(self.configuration))
        if step == "planning_engine":
            stage_input('planning_engine', {'planning_input': o['planning_input_builder']})
            return await c.planning_engine.plan(o["planning_input_builder"])
        if step == "validator":
            stage_input('validator', {'itinerary': o['planning_engine'],
                'planning_input': o['planning_input_builder']})
            return await c.validator.validate(o["planning_engine"], o["planning_input_builder"])
        stage_input('explainer', {'itinerary': o['planning_engine'], 'validation': o['validator']})
        return await c.explainer.explain(o["planning_engine"], o["validator"])

    @staticmethod
    def _budget_input(run, outputs):
        options = {}
        if getattr(run, "interaction", None):
            options = effective_budget_facts(run.interaction.budget_facts, outputs["request_parser"],
                outputs["constraint_planner"], outputs["destination_agent"], outputs["place_agent"])
            resolved = options["must_visit_resolutions"]
            facts = run.interaction.budget_facts.must_visit_resolutions
            for issue in run.interaction.recommendation_issues:
                if (issue.code == RecommendationCode.UNRESOLVED_MUST_VISIT and len(issue.place_ids) > 1
                        and issue.reference in resolved and resolved[issue.reference] != facts.get(issue.reference)):
                    resolved[issue.reference] = None
            options["must_visit_place_ids"] = sorted({key for key in resolved.values() if key})
        return BudgetInput(request=outputs['request_parser'], destination=outputs['destination_agent'],
                           time_constraints=outputs['constraint_planner'], places=outputs['place_agent'],
                           recommendation_report=run.recommendation_report, **options)

    def _ask_planner(self, run, fields, *, issues=()):
        wording = None
        if any(issue.code in {"trip_boundary_conflict", "conflicting_constraints"} for issue in issues):
            wording = ("Giờ đến hoặc giờ rời đang xung đột với khung hoạt động. "
                       "Bạn có thể xác nhận lại giờ địa phương không?")
        StateMachine(run, self.persistence).clarify(fields, request=run.outputs["request_parser"], wording=wording)

    def _ask_about_meal_times(self, run, error):
        """The user decides between a required meal and the day hours. Neither is changed here."""
        statement, choice = meal_conflict_text([item for issue in error.issues for item in issue.meal_conflicts])
        sm = StateMachine(run, self.persistence)
        if run.state.clarification_round >= run.state.max_clarification_rounds:
            run.explanation = f"{statement} {choice}"
            sm.fail(run.state.current_step, error.code, error.message)
            return
        kept = "Lịch hiện tại vẫn được giữ cho đến khi bạn chọn. " if run.edit is not None else ""
        sm.issue_question(QuestionSpec("trip_request", ("meal_requirements", "omitted_meals", "daily_preferences"),
                                       wording=f"{statement} {kept}{choice}", resolves_conflict=True),
                          request=run.outputs["request_parser"])

    def _update_episode_policy(self, r, request):
        episode = r.state.destination_episode
        if episode is None:
            return
        policy = SelectionPolicy.model_validate(request.destination.model_dump(
            include=set(SelectionPolicy.model_fields)))
        if self.persistence:
            episode = self.persistence.update_episode_policy(r, policy)
        else:
            episode = DestinationEpisode.model_validate(episode.model_dump() | policy.model_dump())
        StateMachine(r).update(destination_episode=episode)

    @staticmethod
    def _has_resolved_destination(r, request):
        result = r.resolved_destination
        return bool(result and result.destination_source in {'user', 'AGENT_DELEGATED', 'SYSTEM_DEFAULT'}
            and request.destination.destination_source == result.destination_source
            and all(not getattr(request.destination, field) or
                    getattr(request.destination, field) == getattr(result.selected_region, field)
                    for field in ('city', 'province', 'country'))
            and request.destination.city)

    def _prepare_destination_turn(self, r, request, state):
        """Bind permission to a real subsequent user turn and its offered list."""
        raw = state.get('answer_raw')
        if raw is None or state.get('destination_input_applied'):
            return request
        conversation = r.destination_conversation
        conversation.last_feedback = raw
        conversation.delegated_candidate_ids = []  # A grant is never reusable.
        action = state.get('destination_action', 'none')
        previous_request = state.get('previous_request')
        new_explicit = (request.destination.selection_intent == 'EXPLICIT'
            and request.destination.city
            and (request.destination.city != (previous_request.destination.city if previous_request else None)
                 or 'destination.city' in state.get('user_changed_fields', ())))
        provenance = dict(source='user', evidence=raw)
        episode = r.state.destination_episode
        if episode:
            provenance['episode_id'] = episode.episode_id
            answered = next((a for a in reversed(r.answers_history)
                if a.episode_id == episode.episode_id and a.answer_raw == raw), None)
            if answered:
                provenance['question_id'] = answered.question_id
        request = apply_destination_action(request, conversation, action, provenance,
                                           new_explicit=new_explicit, resolved=r.resolved_destination)
        if not self._has_resolved_destination(r, request):
            r.resolved_destination = None
            conversation.phase = 'consulting'
            conversation.decision_source = None
        return request

    def _destination_selection(self, r, value):
        request = r.outputs['request_parser']
        conversation = r.destination_conversation
        if self._has_resolved_destination(r, request) and value == r.resolved_destination:
            return value
        try:
            value = validate_destination_output(request, value, conversation)
        except (ApplicationError, ValueError) as exc:
            raise ApplicationError('llm_output_invalid', str(exc)) from exc
        if value.selection_status == 'selected':
            selected = value
            resolved_request = apply_resolved_destination(request, selected)
            if self.require_destination_timezone:
                resolved_request = apply_destination_timezone(resolved_request, selected.selected_region)
            if resolved_request != request:
                self._save(r, 'request_parser', resolved_request)
                self._update_episode_policy(r, resolved_request)
            r.resolved_destination = selected.model_copy(deep=True)
            conversation.phase = 'resolved'
            conversation.decision_source = selected.destination_source
            conversation.delegated_candidate_ids = []
            return selected
        if value.selection_status == 'needs_user_choice':
            conversation.candidates = deepcopy(value.candidate_regions)
            conversation.candidate_batches.append(deepcopy(value.candidate_regions))
            conversation.delegated_candidate_ids = []
            conversation.phase = 'awaiting_choice'
        return value

    def _ask_destination(self, r, spec, request):
        if any(q.status == 'open' for q in r.pending_questions):
            return  # The last issued question remains actionable at the limit.
        if spec.kind == 'trip_request':
            r.trip_request_fields = list(dict.fromkeys([*r.trip_request_fields, *spec.fields]))
            if (r.state.clarification_round >= r.state.max_clarification_rounds
                    or any(not request.should_ask(path) for path in spec.fields)):
                updated = apply_trip_defaults(request, [spec], policy=self.clarification_policy,
                    exhausted=r.state.clarification_round >= r.state.max_clarification_rounds,
                    question_open=False)
                if updated != request:
                    self._invalidate(r, 'destination_agent')
                    self._save(r, 'request_parser', updated)
                    r.route_provider = 'destination_agent'
                    return
                if r.state.clarification_round >= r.state.max_clarification_rounds:
                    StateMachine(r).fail('destination_agent', 'missing_required_fields',
                        'Trip requirements remain unresolved: ' + ', '.join(spec.fields))
                    return
        else:
            if spec.kind == 'destination_info':
                if not destination_question_allowed(spec.kind, r.state.destination_round,
                                                    r.state.max_destination_rounds):
                    StateMachine(r).update(status='awaiting_relaxation', pending_questions=[], pending_fields=[])
                    return
                r.destination_info_fields = list(dict.fromkeys([*r.destination_info_fields, *spec.fields]))
        StateMachine(r, self.persistence).issue_question(spec, request=request)

    def _maybe_offer_preferences(self, run, request):
        if (self.preference_offer is None or not run.itinerary_requested or run.pending_questions
                or not self._has_resolved_destination(run, request) or request.calendar_deferred
                or unresolved_room_booking(request) or not request.trip.start_date or not request.trip.end_date
                or request.travelers.adults is None or request.travelers.children is None
                or request.travelers.adults + request.travelers.children < 1
                or 'constraint_planner' in run.outputs or run.state.status in {'completed', 'failed'}):
            return False
        offer_id = self.preference_offer(run, request)
        if offer_id is None:
            return False
        run.preference_offer_id = offer_id
        StateMachine(run).update(status='clarifying', pending_questions=[], pending_fields=[])
        return True

    def _collect_trip_request(self, run, request):
        """Use the same collection policy on entry, after A and on checkpoint resume."""
        sm = StateMachine(run, self.persistence)
        duration = request.trip.duration_days
        if request.trip.start_date and request.trip.end_date:
            duration = (request.trip.end_date - request.trip.start_date).days + 1
        required = {'trip.duration_days': duration, 'travelers.adults': request.travelers.adults,
                    'travelers.children': request.travelers.children}
        missing = [path for path, value in required.items() if value is None]
        if not self._has_resolved_destination(run, request):
            if (run.itinerary_requested and not missing and request.destination.selection_intent == 'EXPLICIT'
                    and request.destination.city and requests_only_transport_cost(request.budget)):
                self._stop_transport_only_budget(run)
            elif request.destination.selection_intent == 'UNSPECIFIED':
                fields = [path for path in request.missing_fields if path.startswith('destination.')]
                if fields:
                    sm.clarify(fields, request=request)
            # Agent A can consult with a partial request. It owns any additional
            # information needed to choose a destination.
            return
        if not run.itinerary_requested:
            sm.update(status='clarifying', pending_questions=[], pending_fields=[])
            return

        fields = []
        for path in dict.fromkeys([*missing, *run.trip_request_fields]):
            if path in {'trip.start_date', 'trip.end_date'}:
                continue  # Calendar dates are optional; duration drives relative days.
            if (path not in request.missing_fields and path != 'trip.duration_days'
                    or path in run.destination_info_fields):
                continue
            if path in required and path not in missing:
                continue
            if (run.state.clarification_round >= run.state.max_clarification_rounds
                    and request.meta.field_sources.get(path) == 'default'
                    and path in self.clarification_policy.default_table
                    and getattr(getattr(request, path.split('.')[0]), path.split('.')[1])
                    == self.clarification_policy.default_table[path]):
                continue
            fields.append(path)
        if (request.should_ask(CHILD_AGES_FIELD)
                and run.state.clarification_round < run.state.max_clarification_rounds):
            fields.insert(0, CHILD_AGES_FIELD)
        if not missing and not fields and self._maybe_offer_preferences(run, request):
            return
        if self.execute_handoff and not request.calendar_deferred:
            transport = 'preferences.transport_modes'
            if (selected_transport(request.preferences.transport_modes) is None
                    or request.meta.field_sources.get(transport) == 'default'):
                if request.should_ask(transport):
                    fields.append(transport)
            if run.state.clarification_round < run.state.max_clarification_rounds:
                fields.extend(self._missing_budget_fields(run, request))
                fields.extend(path for path in missing_planner_preferences(
                    request, PlannerDefaults.model_validate(self.defaults)) if request.should_ask(path))
        fields = list(dict.fromkeys(fields))
        if fields:
            sm.clarify(fields, request=request)
        elif missing:
            sm.cannot_plan(missing)
        elif request.travelers.adults + request.travelers.children < 1:
            sm.fail('request_parser', 'invalid_travelers', 'At least one traveler is required')
        elif unresolved_room_booking(request):
            room_fields = [path for path, value in (
                ('trip.room_requirement', request.trip.room_requirement),
                ('trip.lodging_nights', request.trip.lodging_nights),
            ) if value is None and request.should_ask(path)]
            if room_fields and run.state.clarification_round < run.state.max_clarification_rounds:
                sm.clarify(room_fields, request=request, wording=ROOM_BOOKING_QUESTION)
            else:
                run.explanation = ROOM_BOOKING_QUESTION
                sm.update(status='awaiting_relaxation', pending_questions=[], pending_fields=[])
        elif requests_only_transport_cost(request.budget):
            self._stop_transport_only_budget(run)
        elif self.execute_handoff:
            transport = 'preferences.transport_modes'
            if (selected_transport(request.preferences.transport_modes) is None
                    or request.meta.field_sources.get(transport) == 'default'):
                sm.clarify([transport], request=request)

    @staticmethod
    def _missing_budget_fields(run, request):
        if run.state.clarification_round >= run.state.max_clarification_rounds:
            return []
        return [path for path in ('budget.amount', 'budget.scope')
                if request.should_ask(path) and getattr(request.budget, path.split('.')[1]) is None]

    def _collect_budget(self, run, request):
        fields = self._missing_budget_fields(run, request)
        if fields:
            StateMachine(run, self.persistence).clarify(fields, request=request)

    def _stop_transport_only_budget(self, run):
        run.explanation = ("Lịch trình chưa tính chi phí di chuyển. Bạn cho mình ngân sách cho ít nhất một khoản "
                           "gồm lưu trú, ăn uống, tham quan hoặc hoạt động để lập lịch nhé.")
        StateMachine(run, self.persistence).update(status='awaiting_relaxation')

    def _issue_constraint_proposal(self, run, request, current, proposed, reason, wording):
        if run.edit is not None:
            return  # A failed edit returns to the accepted itinerary instead of relaxing its conditions.
        sm = StateMachine(run, self.persistence)
        fields = tuple(path for path in current if current[path] != proposed[path])
        proposal = ConstraintProposal(proposal_id=str(uuid4()), fields=list(fields),
            current_values={path: current[path] for path in fields},
            proposed_values={path: proposed[path] for path in fields}, reason=reason)
        spec = QuestionSpec('trip_request', fields, constraint_proposal=proposal, wording=wording)
        sm.issue_question(spec, request=request)

    def _outcome(self, r, step, value):
        sm, o = StateMachine(r), r.outputs
        if step == 'request_parser':
            self._collect_trip_request(r, value)
        elif step == "destination_agent":
            request = r.outputs['request_parser']
            if value.selection_status == 'selected' and value.destination_source in {'user', 'AGENT_DELEGATED'}:
                # The destination can become resolved in this node. Apply the
                # same planning blockers used when it was resolved earlier.
                self._collect_trip_request(r, request)
                return
            from ai.workflows.clarification.clarification_questions import specifications
            specs = specifications(value)
            if not specs:
                sm.update(status='awaiting_relaxation', pending_questions=[], pending_fields=[])
                return
            spec = specs[0]
            if value.selection_status == 'needs_more_info':
                fields = tuple(dict.fromkeys(field for item in specs if item.kind == spec.kind
                                             for field in item.fields))
                spec = QuestionSpec(spec.kind, fields)
            self._ask_destination(r, spec, request)
        elif step == "place_agent":
            if self.budget_agent is not None:
                return  # Carry shortages and unresolved places into the handoff.
            required = resolve_places(o["request_parser"].destination.must_visit, value)
            if not value or None in required.values():
                r.route_provider, r.route_reason = "place_agent", "empty_or_missing_required_places"
                r.candidate_limit = min(r.candidate_limit + 100, self.limits.max_candidates)
        elif step == "budget_module":
            if isinstance(value, BudgetEvaluation):
                if r.interaction:
                    for pending in r.interaction.pending_progress:
                        assessment = assess_progress(pending.target, pending.outcome, pending.accepted_ids,
                                                     pending.before, target_metrics(
                                                         pending.target, value, o["constraint_planner"]))
                        if assessment != "PROGRESSED":
                            r.interaction.search_stop = RouteReason(assessment)
                    r.interaction.pending_progress = []
                return
            request = o["request_parser"]
            must = set(resolve_places(request.destination.must_visit, o["place_agent"]).values())
            limit = request.budget.amount
            # Optional candidates may be skipped: never sum the entire catalog as a hard limit.
            required_cost = sum(p.estimated_total_cost.max for p in value.places if p.place_id in must and p.estimated_total_cost)
            allowed = None if limit is None else limit * (1 + request.budget.max_overrun_percent / 100)
            ids = {p.place_id for p in o["place_agent"]}
            if value.missing_costs or any(p.price_status == "UNKNOWN" for p in value.places) or {p.place_id for p in value.places} != ids or (allowed is not None and required_cost > allowed):
                r.route_provider, r.route_reason = "place_agent", "missing_costs_or_required_cost_exceeds_budget"
                r.candidate_limit = min(r.candidate_limit + 100, self.limits.max_candidates)
        elif step == "planning_input_builder" and isinstance(value, PlanningHandoff):
            # A missing amount is actionable. A catalog price or a missing route is not.
            request = o['request_parser']
            if 'per_person_budget_unavailable' in value.blockers and request.budget.currency == 'VND':
                self._collect_budget(r, request)
        elif step == "planning_engine":
            if value.status in {"infeasible", "partial"}:
                self._attempt(r, "infeasible", value.diagnostics.unsatisfied_constraints)
                code, target = self._infeasibility_route(value)
                r.planning_failure_code = code
                if (value.relaxation_suggestions or (value.diagnostics.native_solver_status and target is None)
                        or (value.diagnostics.native_solver_status and target == "place_agent"
                            and r.recommendation_report is not None)):
                    if value.diagnostics.native_solver_status:
                        r.explanation = PLANNING_FAILURE_MESSAGES.get(code, PLANNING_MESSAGES["infeasible"])
                    sm.update(status="awaiting_relaxation")
                else:
                    r.route_provider = target or "place_agent"
                    r.route_reason = code if target else "infeasible_expand_candidates"
                    if r.route_provider == "place_agent":
                        r.candidate_limit = min(r.candidate_limit + 100, self.limits.max_candidates)
            elif value.status == "error":
                self._attempt(r, "error", value.diagnostics.unsatisfied_constraints)
                code = {"UNKNOWN": "solver_search_timeout", "MODEL_INVALID": "solver_model_invalid"}.get(
                    value.diagnostics.native_solver_status, "solver_error")
                r.planning_failure_code = code
                sm.fail(step, code, "Engine reported " + (value.diagnostics.native_solver_status or "an error"))
        elif step == "validator":
            if value.is_valid and value.suggested_action == "ask_user" and any(w.rule == "meal_coverage" for w in value.warnings):
                self._attempt(r, "infeasible", ["meal_coverage_incomplete"])
                self._ask_about_missing_meals(r, o["request_parser"], [w for w in value.warnings if w.rule == "meal_coverage"])
                return
            self._attempt(r, "accepted" if value.is_valid and value.suggested_action == "accept" else "hard_violation", [v.type for v in value.violations])
            if not value.is_valid or value.suggested_action != "accept":
                r.planning_failure_code = "validation_rejected"
            if value.suggested_action == "accept" and not value.is_valid:
                sm.fail(step, "validation_rejected", "Validator acceptance requires is_valid")
            elif value.suggested_action == "ask_user":
                if o["planning_engine"].relaxation_suggestions:
                    sm.update(status="awaiting_relaxation")
                else:
                    StateMachine(r, self.persistence).clarify(
                        ["additional_constraints"], request=o['request_parser'])
            elif value.suggested_action == "fail":
                sm.fail(step, "validation_rejected", "Validator rejected itinerary")
            elif value.suggested_action == "replan":
                if r.repair_rounds >= self.limits.max_repair_rounds:
                    r.explanation = ('Lịch trình vẫn không đạt kiểm tra sau số lần sửa cho phép. '
                        'Bạn có thể điều chỉnh các yêu cầu chuyến đi.')
                    sm.update(status='awaiting_relaxation')
                else:
                    r.repair_rounds += 1
                    r.route_reason = "validator_replan:" + ",".join(v.rule for v in value.violations)
        elif step == "explainer":
            r.explanation = value
            r.final_result = o["planning_engine"].model_copy(deep=True)
            sm.update(status="completed")

    async def run_turn(self, request: TripRequest | None = None, *, current_date, previous=None,
                       requested_action='itinerary_planning', destination_action='none',
                       user_changed_fields=(), from_chat=False, workflow_id=None, episode_id=None,
                       question_id=None, expected_transitions=None, answer=None,
                       answer_raw=None, trip_id=None, request_id=None, legacy=False, consultation=None,
                       edit_instructions=None):
        params = dict(edit_instructions=edit_instructions, current_date=current_date, previous=previous,
            requested_action=requested_action, destination_action=destination_action,
            user_changed_fields=user_changed_fields, from_chat=from_chat, workflow_id=workflow_id,
            episode_id=episode_id, question_id=question_id, expected_transitions=expected_transitions,
            answer=answer, answer_raw=answer_raw, trip_id=trip_id, request_id=request_id, legacy=legacy,
            consultation=consultation)
        from ai.agents.recommendation.features import verification_turn
        transaction = getattr(self.persistence, 'graph_transaction', nullcontext)
        if not current_diagnostic_identity().get('run_id'):
            # Direct/offline graph callers have no HTTP envelope. Give every
            # invocation its own run ID while keeping the public API unchanged.
            with diagnostic_scope(conversation_id='standalone', run_id=uuid4(),
                                  workflow_id=previous.state.request_id if previous else request_id,
                                  trip_id=trip_id):
                log_execution(step='run_turn', event_type='run_turn', phase='started',
                    result={'direct_graph_call': True, 'has_previous_run': previous is not None,
                            'user_input': answer_raw})
                try:
                    with transaction(), verification_turn():
                        result = await self._run_turn(request, **params)
                    log_execution(step='run_turn', event_type='run_turn', phase='completed',
                        result={'status': result.run.state.status if result.run else 'not_scheduled',
                                'error_code': result.error})
                    return result
                except Exception as exc:
                    log_execution(step='run_turn', event_type='run_turn', phase='failed',
                                  error=exc)
                    raise
        with transaction(), verification_turn():
            return await self._run_turn(request, **params)

    async def _run_turn(self, request, *, current_date, previous, requested_action, destination_action,
                        user_changed_fields, from_chat, workflow_id, episode_id, question_id,
                        expected_transitions, answer, answer_raw, trip_id, request_id, legacy, consultation=None,
                        edit_instructions=None):
        from ai.workflows.turns import check_reference, TurnResult, StaleTurn, seed_after_failed
        question = check_reference(previous, workflow_id=workflow_id, episode_id=episode_id,
            question_id=question_id, answer=answer, expected_transitions=expected_transitions)
        if request is None:
            request = previous.outputs.get('request_parser') if previous else None
            if request is None:
                raise ValueError('A structured request or resumable workflow is required')
        limit_changed = False
        if previous and previous.state.status not in {'failed', 'completed'}:
            previous = previous.model_copy(deep=True)
            limit_changed = self._apply_destination_limit(previous)
        if question and question.kind == "planning_interaction":
            if answer is None or previous.interaction is None:
                raise StaleTurn("Planning question requires a typed answer")
            previous = self._apply_planning_answer(previous, question, answer)
            request = previous.outputs["request_parser"]
            answer_raw = answer = question = None
        if answer is not None:
            if answer_raw is not None and answer_raw != answer.answer_raw:
                raise StaleTurn('Answer text differs from its reference')
            answer_raw = answer.answer_raw
            destination_action = answer.destination_action if answer.destination_action != 'none' else destination_action
        old = previous.outputs.get('request_parser') if previous else None
        destination_choice_context = bool(
            question and question.kind == 'destination_choice'
            or previous and question is None and previous.destination_conversation.phase == 'awaiting_choice')
        option_id = selected_option(answer_raw, question) if not from_chat else None
        if from_chat and requested_action == 'destination_recommendation' and previous and (
                previous.resolved_destination and destination_action == 'none'):
            destination_action = 'suggest_again'
        validate_trip_request(request.model_dump(mode='json'))
        if previous and answer_raw is None and previous.state.status in {
                'completed', 'clarifying', 'awaiting_relaxation'}:
            # No nodes will run. Only a changed live limit needs a checkpoint.
            if limit_changed and self.persistence:
                self.persistence.finish_graph(previous)
            retained = previous.model_copy(deep=True)
            return TurnResult(retained.outputs.get('request_parser', request), run=retained,
                              error='INVALID_ANSWER' if retained.state.status == 'clarifying'
                              and retained.explanation else None)
        if previous and previous.state.status == 'failed':
            if legacy or answer_raw is None:
                retained = previous.model_copy(deep=True)
                log_execution(run_id=retained.state.request_id, trip_id=retained.state.trip_id,
                    step='run_turn.completed', result={'run': retained, 'status': 'retained_failed'})
                return TurnResult(old, run=retained)
            request = seed_after_failed(request if from_chat else old,
                                        request.destination, answer_raw)
            if self.persistence:
                request_id, episode, request = self.persistence.new_workflow_after_failed(previous, request)
                trip_id = previous.state.trip_id
            else:
                request_id, trip_id = uuid4(), previous.state.trip_id
            previous = None
        # Reuse a completed result for equivalent input. Check this before
        # prepare_turn resets the persisted status of a completed workflow.
        if previous and not legacy and question is None and answer_raw is not None:
            handoff = previous.outputs.get("planning_input_builder")
            pending_plan = (self.execute_handoff and isinstance(handoff, PlanningHandoff)
                            and previous.planning_outcome in {None, "timeout"})
            pending_constraints = (requested_action in {'itinerary_planning', 'itinerary_modification'}
                                   and previous.state.status == 'awaiting_relaxation'
                                   and previous.state.current_step == 'constraint_planner'
                                   and 'constraint_planner' not in previous.outputs
                                   and previous.planning_outcome is None)
            if ((previous.interaction or previous.planning_outcome) and not (pending_plan or pending_constraints)
                and old is not None and destination_action == 'none'
                and (previous.itinerary_requested or requested_action not in {'itinerary_planning', 'itinerary_modification'})
                and previous.preference_offer_id is None
                and not (edit_instructions and edit_instructions.replace)
                and semantic_request(old, request) is old):
                retained = previous.model_copy(deep=True)
                message = '\n\n'.join(
                    CHILD_AGES_PENDING_REPLY if CHILD_AGES_FIELD in item.fields else item.question
                    for item in retained.pending_questions
                )
                return TurnResult(old, message or retained.explanation or 'Đã ghi nhận yêu cầu.', run=retained)
            if pending_constraints and previous.interaction:
                previous.interaction.phase = "RUNNING"
                previous.interaction.decision = None
        if not legacy and self.persistence:
            trip_id, request_id = self.persistence.prepare_turn(request, previous,
                trip_id=trip_id, request_id=request_id)
        if previous and question is not None and edit_instructions and previous.edit is not None:
            # A reply to a question of this edit can also say what to keep or swap.
            previous = previous.model_copy(deep=True)
            self._start_edit(previous, edit_instructions)
        # An unreferenced input is an edit. It may supersede an open question,
        # but a referenced response was already checked above and cannot escape it.
        if previous and not legacy and question is None and answer_raw is not None:
            previous = previous.model_copy(deep=True)
            if requested_action == 'itinerary_modification' and self.execute_handoff and self.stop_after is None:
                self._start_edit(previous, edit_instructions)
            if previous.pending_questions:
                if any(q.status == 'legacy' for q in previous.pending_questions):
                    raise StaleTurn('Legacy questions are read-only; start a new workflow')
                planning = next((q for q in previous.pending_questions if q.kind == "planning_interaction"), None)
                if planning and previous.interaction and CHILD_AGES_FIELD in planning.fields:
                    previous.interaction.child_ages_asked = True
                if (planning and previous.interaction
                    and self._edit_dependency(previous, request) == "planning_input_builder"):
                    return self._rebind_planning_question(previous, request, planning)
                if self.persistence:
                    self.persistence.supersede_questions(previous)
                StateMachine(previous).update(pending_questions=[], pending_fields=[])
            if (previous.state.status == 'completed' and (
                    previous.planning_outcome == "completed" or not self._has_resolved_destination(previous, request))):
                if self.persistence:
                    episode = self.persistence.restart_completed_episode(previous, request)
                else:
                    episode = DestinationEpisode(episode_id=uuid4(), request_id=previous.state.request_id,
                        max_destination_rounds=self.clarification_policy.max_destination_rounds,
                        **request.destination.model_dump(include=set(SelectionPolicy.model_fields)))
                StateMachine(previous).update(destination_episode=episode, destination_round=0,
                    max_destination_rounds=episode.max_destination_rounds)
        raw = answer_raw or ''
        if (not from_chat and previous and previous.destination_conversation.phase != 'resolved'
                and previous.destination_conversation.candidates
                and delegates_destination(raw, destination_context=destination_choice_context)
                and destination_action != 'suggest_again'):
            destination_action = 'delegate'
        if question is not None and answer is None and option_id:
            answer = AnswerHistory(answer_id=uuid4(), question_id=question.question_id,
                episode_id=question.episode_id, round=question.round, kind=question.kind,
                asked_fields=question.fields, question=question.question,
                answer_raw=raw, resolved_fields=['destination.city'], declared_unknown_fields=[],
                selected_option_id=option_id)
        run = await self._execute(request, current_date=current_date, previous=previous,
            answer_raw=answer_raw, answer=answer, trip_id=trip_id, request_id=request_id,
            parsed_input=from_chat, canonical=not legacy, consultation=consultation,
            requested_action=requested_action,
            destination_action=destination_action,
            user_changed_fields=user_changed_fields)
        # The reason belongs to this turn only, not to the restored run.
        failure, run._edit_failure = run._edit_failure, None
        value = run.outputs.get('request_parser', request)
        if run.preference_offer_id is not None:
            reply = "Bạn muốn sử dụng những sở thích nào cho chuyến đi này?"
        elif run.pending_questions:
            messages = []
            for q in run.pending_questions:
                options = '\n'.join(f'{o.rank}. **{o.city}** — {o.reason}'
                    for o in sorted(q.options, key=lambda o: o.rank or 0))
                messages.append((options + '\n\n' if options else '') + q.question)
            reply = '\n\n'.join(messages)
        elif failure is not None:
            reply = failure.explanation
        elif run.planning_outcome:
            reply = run.explanation
        elif run.state.status == "awaiting_relaxation" and unresolved_room_booking(value):
            reply = ROOM_BOOKING_QUESTION
        elif (run.state.status in {'failed', 'awaiting_relaxation'} and run.errors
              and '[missing_required_fields]' in run.errors[-1].message):
            reply = ('Chưa thể lập lịch trình vì thiếu dữ liệu bắt buộc và chưa có giá trị '
                     'mặc định phù hợp. Quyết định của bạn đã được giữ lại.')
        elif run.state.status == 'failed':
            destination = run.outputs.get('destination_agent')
            if destination and destination.selection_status == 'no_valid_candidate':
                reply = destination.selection_reason + ' Bạn có thể chọn một khu vực khác.'
            elif any(error.message.startswith('[place_reference_conflict]') for error in run.errors):
                reply = ('Một địa điểm vừa được yêu cầu ghé, vừa nằm trong danh sách cần tránh. '
                         'Bạn hãy gửi lại điểm đến và xác nhận muốn ghé hay tránh địa điểm đó.')
            elif run.recommendation_report and run.route_reason == 'empty_or_missing_required_places':
                reply = ('Danh mục không có đủ địa điểm đáp ứng các ràng buộc của chuyến đi. '
                         'Bạn có thể chọn khu vực khác hoặc gửi lại yêu cầu đã điều chỉnh.')
            else:
                reply = 'Không thể hoàn tất yêu cầu này. Bạn có thể gửi một điểm đến mới để bắt đầu yêu cầu mới.'
        else:
            reply = run.explanation or 'Đã ghi nhận yêu cầu.'
        if run.destination_confirmation:
            reply = run.destination_confirmation + ('\n\n' + reply if run.pending_questions or run.planning_outcome
                or run.state.status in {'failed', 'awaiting_relaxation'} else '')
        return TurnResult(value, reply,
            'INVALID_ANSWER' if run.state.status == 'clarifying' and run.explanation
            and run.planning_outcome is None else None,
            run=run, edit_failure=failure)

    def _start_edit(self, run, instructions):
        """Save the accepted itinerary before the first change of an edit."""
        plan = bind_instructions(run, instructions) if instructions else None
        if is_accepted(run):
            run.edit = ItineraryEdit(accepted=snapshot_accepted(run))
        if run.edit is None:
            return
        if plan is not None:
            run.edit.plan = plan
        if plan is not None and plan.replacements and run.interaction and "planning_input_builder" in run.outputs:
            # A swap can leave the request unchanged and must still be solved again.
            interaction = run.interaction
            interaction.input_revision = max(interaction.input_revision, run.highest_revision) + 1
            interaction.decision = None
            interaction.search_stop = None
            interaction.phase = "RUNNING"
            self._invalidate(run, "planning_input_builder")

    def _finish_edit(self, run):
        """Accept the edited itinerary, wait for an answer, or return to the previous itinerary."""
        if run.state.status == "completed" and run.planning_outcome == "completed":
            run.edit = None
            return run
        if (run.pending_questions or run.awaiting_final_resolve or run.preference_offer_id is not None
                or (run.interaction and run.interaction.pending_search)):
            return run
        failure = EditFailure(
            code=run.planning_failure_code or (run.errors[-1].code if run.state.status == "failed" and run.errors
                                               else "planning_input_blocked"),
            explanation=run.explanation or "Chưa thể áp dụng thay đổi này vì thiếu dữ liệu hoặc có lỗi khi xử lý.")
        restored = restore_accepted(run)
        restored.history.append(dict(event="edit_rolled_back", code=failure.code, explanation=failure.explanation,
                                     abandoned_revision=run.interaction.input_revision if run.interaction else None))
        log_execution(run_id=run.state.request_id, trip_id=run.state.trip_id, step="itinerary_edit",
                      event_type="workflow.edit", phase="rolled_back",
                      result={"code": failure.code, "explanation": failure.explanation,
                              "restored_itinerary_id": restored.state.artifacts.itinerary_id})
        restored._edit_failure = failure
        return restored

    def _rebind_planning_question(self, run, request, question):
        from ai.workflows.turns import TurnResult

        self._apply_request_edit(run, request)
        revision = run.interaction.input_revision
        payload = question.interaction
        if self.persistence:
            rebound = self.persistence.rebind_planning_question(
                run, question, payload["dependency_fingerprint"], revision)
        else:
            rebound = PendingQuestion.model_validate(
                question.model_dump() | {"interaction": payload | {"input_revision": revision}})
        run.interaction.phase = "WAITING_USER"
        StateMachine(run).update(status="clarifying", pending_questions=[rebound], pending_fields=rebound.fields)
        if self.persistence:
            self.persistence.sync(run)
            self.persistence.save_graph(run)
        reply = CHILD_AGES_PENDING_REPLY if CHILD_AGES_FIELD in rebound.fields else rebound.question
        return TurnResult(run.outputs["request_parser"], reply, run=run)

    def _apply_planning_answer(self, previous, question, answer):
        from ai.schemas.interaction_contracts import InteractionAnswer
        from ai.workflows.turns import StaleTurn

        run = previous.model_copy(deep=True)
        interaction = run.interaction
        data = self._budget_input(run, run.outputs)
        issued = InteractionQuestion.model_validate(question.interaction)
        submitted = InteractionAnswer.model_validate(answer.interaction)
        evaluation = run.outputs.get("budget_module")
        if issued.input_revision != interaction.input_revision:
            raise StaleTurn("Planning question was issued for different input")
        try:
            if isinstance(submitted.action, ApproveScope):
                submitted.validate_for(issued)
                evidence = issued.evidence
                if not isinstance(evidence, ScopeEvidence) or submitted.action.area_ids != evidence.proposed_area_ids:
                    raise ValueError("scope differs from the exact areas offered")
                request, facts = data.request, interaction.budget_facts
                interaction.approved_subarea_ids = sorted(set(
                    interaction.approved_subarea_ids + submitted.action.area_ids))
                interaction.input_revision += 1
            else:
                request, facts = apply_budget_answer(submitted, issued, data, evaluation,
                                                    interaction.budget_facts, answer.answer_id)
        except ValueError as exc:
            raise StaleTurn(str(exc)) from exc
        if self.persistence:
            self.persistence.answer_question(run, answer)
        interaction.closed_question_bases.add(issued.dependency_fingerprint)
        if CHILD_AGES_FIELD in issued.fields:
            interaction.child_ages_asked = True
        if facts != interaction.budget_facts:
            interaction.budget_facts = facts
            interaction.input_revision += 1
            self._invalidate(run, "budget_module")
        if request != data.request:
            self._apply_request_edit(run, request)
        interaction.phase = "RUNNING"
        interaction.decision = None
        run.answers_history.append(answer)
        StateMachine(run).update(status="planning", pending_questions=[], pending_fields=[])
        return run

    async def run(self, request: TripRequest, **kwargs):
        """Compatibility adapter; all scheduling remains in run_turn."""
        return (await self.run_turn(request, legacy=True, **kwargs)).run

    def _apply_destination_limit(self, run):
        """Rebind live configuration without resetting history or open questions."""
        maximum = self.clarification_policy.max_destination_rounds
        if run.state.max_destination_rounds == maximum:
            return False
        episode = run.state.destination_episode
        if self.persistence:
            episode = self.persistence.configure_destination_limit(run, maximum)
        elif episode:
            episode = episode.model_copy(update={'max_destination_rounds': maximum})
        StateMachine(run).update(max_destination_rounds=maximum, destination_episode=episode)
        return True

    async def _execute(self, request: TripRequest, *, current_date: date, previous: GraphRun | None = None,
                  answer_raw: str | None = None, answer: AnswerHistory | None = None,
                  trip_id=None, request_id=None, parsed_input=False, canonical=False,
                  requested_action='itinerary_planning',
                  destination_action='none', user_changed_fields=(), consultation=None):
        validate_trip_request(request.model_dump(mode='json'))
        if answer is not None:
            answer = AnswerHistory.model_validate(answer.model_dump())
            if answer_raw is not None and answer_raw != answer.answer_raw:
                raise InvalidAnswer('Answer text differs from its snapshot')
            answer_raw = answer.answer_raw
            question = next((q for q in previous.pending_questions if q.status == 'open'), None) if previous else None
            if question is None:
                raise InvalidAnswer('No open question for this answer')
            answer.validate_for(question)
        r = previous.model_copy(deep=True) if previous else GraphRun(state=WorkflowState(
            request_id=request_id or uuid4(), trip_id=trip_id or uuid4(), status="parsing",
            current_step="request_parser", completed_steps=[], artifacts={}, clarification_round=0,
            max_clarification_rounds=self.clarification_policy.max_clarification_rounds,
            max_destination_rounds=self.clarification_policy.max_destination_rounds,
            pending_fields=[], retry_count=0))
        if consultation is not None and previous is None:
            r.destination_conversation = consultation.conversation.model_copy(deep=True)
            if consultation.resolved and consultation.resolved.destination_source == 'AGENT_DELEGATED':
                r.resolved_destination = consultation.resolved.model_copy(deep=True)
        if (previous is None and canonical and self.interactions_enabled and self.budget_agent is not None
            and (self.persistence is not None or not self.interactions_account_only)):
            r.interaction = InteractionState(
                workflow_id=r.state.request_id, search_limits=self.search_limits,
                planning_question_limit=self.clarification_policy.limit_for("planning_interaction"),
            )
        if requested_action == 'destination_recommendation':
            r.itinerary_requested = bool(previous and previous.state.status != 'completed'
                                         and previous.itinerary_requested)
        elif requested_action in {'itinerary_planning', 'itinerary_modification'} and (not previous or parsed_input):
            r.itinerary_requested = True
        elif previous is None and requested_action in {'destination_selection', 'selection_delegation'}:
            r.itinerary_requested = False
        self._apply_destination_limit(r)
        update_diagnostic_identity(workflow_id=r.state.request_id, trip_id=r.state.trip_id)
        if previous and previous.limits:
            self.limits = previous.limits.model_copy(deep=True)
        r.limits = self.limits.model_copy(deep=True)
        if canonical and previous is None:
            policy = SelectionPolicy.model_validate(request.destination.model_dump(
                include=set(SelectionPolicy.model_fields)))
            episode = (self.persistence.ensure_episode(r, policy) if self.persistence else
                DestinationEpisode(episode_id=uuid4(), request_id=r.state.request_id,
                    max_destination_rounds=r.state.max_destination_rounds, **policy.model_dump()))
            StateMachine(r).update(destination_episode=episode, destination_round=episode.destination_round)
        # Prior unresolved outbound operations retain the reconciliation checkpoint.
        if r.awaiting_final_resolve and not r.interaction:
            r.awaiting_final_resolve = False
        r.destination_confirmation = None
        if previous and not r.destination_conversation.candidates:
            # Resume pre-refactor offers from their issued snapshot without
            # inventing a delegation or trusting an earlier automatic decision.
            offered = next((q for q in r.pending_questions
                if q.status == 'open' and q.kind == 'destination_choice'), None)
            if offered:
                candidates = [CandidateRegion(**option.model_dump(exclude={'option_id'}))
                              for option in offered.options]
                r.destination_conversation = DestinationConversation(phase='awaiting_choice',
                    candidates=candidates, candidate_batches=[deepcopy(candidates)])
        log_execution(run_id=r.state.request_id, trip_id=r.state.trip_id, step='run_turn.started',
            event_type='workflow.run', phase='started', result={'current_date': current_date, 'request': request,
                    'previous_status': previous.state.status if previous else None,
                    'previous_state': previous.state if previous else None,
                    'parsed_input': parsed_input, 'canonical': canonical})
        old = r.outputs.get("request_parser")
        if previous:
            if answer_raw is not None:
                r.preference_offer_id = None
            if self.budget_agent is not None and answer_raw is None:
                if old is not None and request != old:
                    from ai.workflows.turns import StaleTurn
                    raise StaleTurn('Changed input requires an explicit edit to the workflow')
                if old is not None and old != request:
                    invalidate = "constraint_planner" if old.meal_requirements != request.meal_requirements else "place_agent"
                    self._invalidate(r, invalidate)
                    self._save(r, "request_parser", request)
                evaluation = r.outputs.get("budget_module")
                legacy_evidence = (isinstance(evaluation, BudgetEvaluation) and (
                    bool(evaluation.trip_budget.transport_reserve_per_person) or (
                        r.interaction is None and not {"diagnostics", "required_cost"} <= evaluation.model_fields_set)))
                if evaluation is not None and (not isinstance(evaluation, BudgetEvaluation) or legacy_evidence):
                    self._invalidate(r, 'budget_module')
                    if r.route_provider == "place_agent" and r.route_reason == "missing_costs_or_required_cost_exceeds_budget":
                        r.route_provider = r.route_reason = None
                handoff = r.outputs.get('planning_input_builder')
                if isinstance(handoff, PlanningHandoff):
                    if handoff.place_score_ceiling != self.place_score_ceiling:
                        self._invalidate(r, 'place_agent')
                    elif handoff.score_weights != self._score_weights(request):
                        self._invalidate(r, 'planning_input_builder')
            if previous.state.status == 'completed':
                # A completed edit gets a fresh execution budget on the same
                # workflow. Audit history and the transition revision stay intact.
                r.visits = {}
                r.revisions = 0
                r.repair_rounds = 0
                r.retries = 0
                r.stop_reason = None
                r.candidate_limit = 100
            # Execution limits bound one graph invocation, not the number of
            # times a user may refine or reject destination suggestions.
            if answer_raw is not None:
                r.visits = {}
                r.revisions = 0
                r.repair_rounds = 0
                r.retries = 0
                r.turn_start_transitions = r.transitions
                r.stop_reason = None
            question = next((q for q in previous.pending_questions if q.status == 'open'), None)
            if question and (not previous.state.destination_episode or
                    question.episode_id != previous.state.destination_episode.episode_id):
                raise InvalidAnswer('Question does not belong to the active episode')
            r.user_updates.append(dict(event="user_update", answer_raw=answer_raw,
                                  previous_status=previous.state.status))
            if previous.state.status == "clarifying" and question is None:
                resolved, unknown = [], []
                data = request.model_dump()
                for path in previous.state.pending_fields:
                    node = data
                    try:
                        for part in path.split("."):
                            node = node[int(part)] if isinstance(node, list) else node[part]
                    except (KeyError, IndexError, TypeError, ValueError):
                        continue
                    decision = data['meta']['field_decisions'].get(path)
                    if path in TRIP_COLLECTION_FIELDS:
                        if decision == 'SPECIFIED':
                            resolved.append(path)
                        elif decision == 'DECLINED':
                            unknown.append(path)
                    elif node is not None or data['meta']['field_sources'].get(path) == 'user':
                        (resolved if node is not None else unknown).append(path)
                request = TripRequest.model_validate(data)
                if previous.pending_questions:
                    r.answers_history.append(AnswerHistory(round=r.state.clarification_round or 1,
                        asked_fields=previous.state.pending_fields,
                        question=' '.join(q.question for q in previous.pending_questions),
                        answer_raw=answer_raw, resolved_fields=resolved,
                        declared_unknown_fields=unknown))
            # A validated user update enters through the TripRequest checkpoint; downstream artifacts are invalidated at entry.
            if answer_raw is not None:
                r.route_provider, r.route_reason = "request_parser", "user_update"
                r.exclude_place_ids = []
            if r.planning_outcome == "timeout" and answer_raw is not None:
                self._invalidate(r, "planning_engine")
            if r.planning_outcome is None:
                r.final_result = None
                r.explanation = None
            status = ('planning' if self.budget_agent is not None and answer_raw is None
                      and previous.state.status == 'planning' else 'parsing')
            StateMachine(r).update(status=status,
                pending_fields=question.fields if question else [],
                pending_questions=[question] if question else [])
        try:
            state = await self.graph.ainvoke(dict(run=r, request=request.model_copy(deep=True),
                current_date=current_date, answer_raw=answer_raw, answer=answer, previous_request=deepcopy(old),
                parsed_input=parsed_input,
                destination_action=destination_action, destination_input_applied=False,
                user_changed_fields=list(user_changed_fields),
                handoff_deadline=(asyncio.get_running_loop().time() + max(0, self.handoff_timeout_seconds - 1)
                                  if self.handoff_timeout_seconds is not None else None),
                replan_outcome=None, replan_failure_code=None, last_solve_signature=None,
                resume_pending=bool(previous and previous.interaction and previous.interaction.pending_search
                                    and answer_raw is None)),
                config={"recursion_limit": self.limits.max_transitions + 3})
        except NodeCancelledError as exc:
            # LangGraph must treat node-raised cancellation as a failure internally.
            # Restore the public cancellation contract only after graph cleanup has finished.
            if isinstance(exc.__cause__, asyncio.CancelledError):
                raise exc.__cause__
            raise
        result = state["run"]
        if result._best is not None and result.planning_outcome != "completed" and (
                result._best.accepted or result.state.status == "failed"):
            self._stop_chat_planning(result, "infeasible")  # A replan ended early or failed.
        result._best, result._replanned = None, set()
        handoff = result.outputs.get("planning_input_builder")
        if (state.get("replan_outcome") and result.state.status in {"parsing", "planning", "validating"}
                and not result.awaiting_final_resolve
                and not (result.interaction and result.interaction.pending_search)):
            self._stop_chat_planning(result, state["replan_outcome"], state.get("replan_failure_code"))
        if (previous and self.execute_handoff and self.stop_after is None and result.itinerary_requested
            and not result.awaiting_final_resolve and result.state.status in {"parsing", "planning"}
            and isinstance(handoff, PlanningHandoff) and result.planning_outcome is not None):
            # Parser normalization can turn an apparent edit into a no-op.
            StateMachine(result).update(current_step=previous.state.current_step, status=previous.state.status)
        if result.edit is not None:
            result = self._finish_edit(result)
        if self.persistence:
            self.persistence.finish_graph(result)
        log_execution(run_id=result.state.request_id, trip_id=result.state.trip_id,
            step='run_turn.completed', event_type='workflow.run', phase='completed', result={
                'state': result.state, 'visits': result.visits, 'transitions': result.transitions,
                'stop_reason': ('limit_exceeded' if result.stop_reason and 'limit' in result.stop_reason
                                else 'awaiting_user_input' if result.state.status in {'clarifying', 'awaiting_relaxation'}
                                else 'awaiting_final_resolve' if result.awaiting_final_resolve
                                else result.state.status),
                'revisions': result.revisions, 'retries': result.retries,
                'output_steps': list(result.outputs), 'attempts': result.attempts,
                'errors': result.errors, 'pending_questions': result.pending_questions,
                'final_result': result.final_result, 'explanation': result.explanation},
            error='workflow_failed' if result.state.status == 'failed' else None)
        return result
