"""Dynamic LangGraph workflow used by HTTP and offline callers.

Components retain their existing contracts. DataRequirement is an explicit,
structured control signal, never inferred from free text or a test call count.
"""
import asyncio
from copy import deepcopy
from datetime import date
from math import isfinite
from typing import TypedDict
from uuid import uuid4

from langgraph.errors import NodeCancelledError
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field, TypeAdapter, ValidationError, field_validator
from sqlalchemy.exc import SQLAlchemyError
from ai.logging import (current_diagnostic_identity, diagnostic_scope, log_execution,
                        update_diagnostic_identity, traced, log_transformation, trace_span)
from shared.validation import validate_trip_request
from shared.clarification_config import destination_question_allowed

from shared.errors import ApplicationError
from ai.agents.runtime.context import execution_identity
from shared.contracts import (AnswerHistory, Attempt, Model, TripRequest, WorkflowState,
                              DestinationResult, DestinationEpisode, SelectionPolicy, PendingQuestion,
                              CandidateRegion, DestinationConversation, TRIP_COLLECTION_FIELDS,
                              RecommendationReport)
from ai.planning.constraint_planner import ConstraintPlanningError
from ai.planning.place_references import resolve_places
from ai.orchestration.workflow_state import OUTPUTS, REFS, STEPS, StateMachine, WorkflowRun
from ai.orchestration.clarification_policy import ClarificationPolicy
from ai.orchestration.clarification_questions import QuestionSpec
from ai.orchestration.trip_request_defaults import apply_trip_defaults, MissingTripData
from ai.orchestration.destination_resolution import (apply_resolved_destination,
    authorize_selection, can_offer_choice, can_select, clear_region_fields, delegates_destination,
    matches_region_constraints, region_key, reject)
from ai.orchestration.destination_response import DestinationWording, render_confirmation
from ai.orchestration.clarification_answers import accept_answer, option_request, selected_option, InvalidAnswer
from ai.agents.destination.catalog import area_key
from ai.orchestration.destination_timezone import apply_destination_timezone
from ai.agents.budget.contracts import BudgetEvaluation, BudgetInput
from ai.orchestration.planning_handoff import PlanningHandoff, prepare_planning_handoff
from ai.orchestration.score_aggregation import ScoreWeights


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
    max_retries: int = Field(default=3, ge=0)
    max_transitions: int = Field(default=80, ge=1)
    max_candidates: int = Field(default=400, ge=100)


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

    @field_validator("outputs", mode="before")
    @classmethod
    def restore_outputs(cls, value):
        return {step: TypeAdapter(OUTPUTS[STEPS.index(step)]).validate_python(output)
                for step, output in value.items()}



class GraphState(TypedDict):
    run: GraphRun
    request: TripRequest
    current_date: date
    answer_raw: str | None
    previous_request: TripRequest | None
    answer: AnswerHistory | None
    parsed_input: bool
    question_drafts: list[dict]
    destination_action: str
    destination_input_applied: bool
    user_changed_fields: list[str]
    destination_choice_context: bool


class LangGraphOrchestrator:
    def __init__(self, components, *, defaults, configuration=None, limits=None,
                 clarification_defaults=None, clarification_policy=None, persistence=None,
                 require_destination_timezone=False, stop_after=None, budget_agent=None,
                 place_score_ceiling=1.1, score_weights=None):
        self.persistence = persistence
        self.require_destination_timezone = require_destination_timezone
        if stop_after is not None and stop_after not in STEPS:
            raise ValueError('Unknown workflow checkpoint')
        self.stop_after = stop_after
        self.components = components
        self.budget_agent = budget_agent
        if not isfinite(place_score_ceiling) or place_score_ceiling <= 0:
            raise ValueError('Place score ceiling must be finite and positive')
        self.place_score_ceiling = place_score_ceiling
        self.score_weights = score_weights or ScoreWeights()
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
        for step in STEPS:
            builder.add_node(step, self._node(step))
            builder.add_conditional_edges(step, self._route,
                                          {name: name for name in (*STEPS, "halt", END)})
        builder.add_node("halt", self._halt)
        builder.add_edge("halt", END)
        builder.add_conditional_edges(START, self._route,
                                      {name: name for name in (*STEPS, "halt", END)})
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
                    'missing_fields': r.outputs['request_parser'].missing_fields if 'request_parser' in r.outputs else [],
                    'pending_questions': r.pending_questions,
                    'evaluated': {'awaiting_final_resolve': r.awaiting_final_resolve,
                        'itinerary_requested': r.itinerary_requested,
                        'stop_reason': r.stop_reason, 'visits': r.visits, 'revisions': r.revisions,
                        'retries': r.retries, 'limits': self.limits,
                        'planning_status': r.outputs['planning_engine'].status if 'planning_engine' in r.outputs else None,
                        'validator_action': r.outputs['validator'].suggested_action if 'validator' in r.outputs else None}})
            return target
        if r.state.status in {"completed", "failed", "clarifying", "awaiting_relaxation"}:
            return route(END, 'terminal_or_waiting_state')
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
                rules = {v.rule for v in o["validator"].violations}
                target = ("place_agent" if rules & {"budget", "price_integrity", "must_visit"}
                          else "constraint_planner" if "input_integrity" in rules
                          else "planning_engine")
            else:
                target = next((s for s in STEPS if s not in o), END)
        if target == END:
            return route(END, 'all_steps_complete')
        if target == "place_agent" and r.recommendation_report is not None:
            r.stop_reason = "place_recommendation_limit"
            return route('halt', r.stop_reason)
        if target == "planning_engine" and r.visits.get(target, 0):
            maximum = min(self.limits.max_retries, r.outputs["planning_input_builder"].solver_config.max_retries)
            if r.retries >= maximum:
                return route('halt', 'retry_limit')
        # Refresh prerequisites before invoking the requested provider.
        next_step = next((s for s in STEPS[:STEPS.index(target)] if s not in r.outputs), target)
        return route(next_step, r.route_reason or ('refresh_prerequisite' if next_step != target else 'next_step'))

    async def _halt(self, state):
        r = state["run"].model_copy(deep=True)
        reason = r.stop_reason or ("transition_limit" if r.transitions - r.turn_start_transitions >= self.limits.max_transitions
                                  else "retry_limit")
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
        return removed

    def _save(self, r, step, value):
        r.outputs[step] = deepcopy(value)
        ref = REFS[STEPS.index(step)]
        if ref:
            artifact_id = uuid4()
            r.artifacts[artifact_id] = TypeAdapter(OUTPUTS[STEPS.index(step)]).dump_python(value, mode="json")
            refs = r.state.artifacts.model_dump()
            refs[ref] = artifact_id
            StateMachine(r).update(artifacts=refs)
            if self.persistence:
                self.persistence.save(r, step, value, artifact_id)
        StateMachine(r).update(completed_steps=list(dict.fromkeys([*r.state.completed_steps, step])))
        log_execution(workflow_id=r.state.request_id, trip_id=r.state.trip_id,
            step=step, event_type='artifact.saved', phase='completed', result={
                'component': step, 'source': 'code: LangGraphOrchestrator._save',
                'artifact_field': ref, 'artifact_id': getattr(r.state.artifacts, ref) if ref else None,
                'output': value})

    def _attempt(self, r, result, violations):
        p = r.outputs["planning_input_builder"]
        StateMachine(r).update(attempts=[*r.attempts, Attempt(
            attempt=len(r.attempts) + 1, step=r.state.current_step,
            random_seed=p.solver_config.random_seed, time_limit_seconds=p.solver_config.time_limit_seconds,
            result=result, violations=violations, itinerary_id=r.state.artifacts.itinerary_id,
            validation_result_id=r.state.artifacts.validation_result_id)])

    def _node(self, step):
        @traced(step, metadata=lambda state: {'execution_mode': state['run'].mode})
        async def invoke(state):
            r = state["run"].model_copy(deep=True)
            sm = StateMachine(r)
            rerun = bool(r.visits.get(step))
            r.transitions += 1
            r.revisions += int(rerun)
            r.visits[step] = r.visits.get(step, 0) + 1
            reason = r.route_reason
            r.route_provider = r.route_reason = None
            refs_before = r.state.artifacts.model_dump(mode="json")
            preserve_destination = (step == 'request_parser' and r.resolved_destination is not None
                and 'destination_agent' in r.outputs
                and state.get('destination_action', 'none') == 'none'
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
                    raw = await self._call(step, r, state)
                finally:
                    execution_identity.reset(token)
                if step == "place_agent" and hasattr(raw, "report"):
                    r.recommendation_report = raw.report
                    if getattr(self.components.place_agent, 'catalog', None) is not None:
                        r.mode = "catalog_place_recommendation"
                        r.notice = "Place recommendations use PostgreSQL and LLM."
                    else:
                        r.mode = "google_places_recommendation"
                        r.notice = "Place recommendations use Google Places and LLM."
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
                            state['answer_raw'], state.get('answer'),
                            destination_action=state.get('destination_action', 'none'),
                            user_changed_fields=state.get('user_changed_fields', ()))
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
                    if fields and self._has_resolved_destination(r, value):
                        try:
                            value = apply_trip_defaults(value, [QuestionSpec('trip_request', tuple(fields))],
                                policy=self.clarification_policy,
                                exhausted=r.state.clarification_round >= r.state.max_clarification_rounds,
                                question_open=any(q.status == 'open' for q in r.pending_questions))
                        except ApplicationError:
                            # Keep the user's latest decisions even if planning cannot proceed.
                            self._save(r, step, value)
                            raise
                if step == 'destination_agent':
                    value = self._destination_selection(r, value)
                log_transformation(raw, value, component=step,
                    source='code: output validation and node processing')
                self._save(r, step, value)
                if step == 'destination_agent' and value.selection_status == 'selected':
                    # Await the complete confirmation before graph routing can
                    # schedule constraint_planner. The reply survives later errors.
                    wording = None
                    compose = getattr(self.components.destination_agent, 'confirmation', None)
                    if compose is not None:
                        token = execution_identity.set(dict(request_id=str(r.state.request_id),
                            trip_id=str(r.state.trip_id), metadata={'step': 'destination_confirmation'}))
                        try:
                            wording = DestinationWording.model_validate(
                                await compose(r.outputs['request_parser'], value))
                        except Exception as exc:
                            log_execution(step='destination_confirmation',
                                event_type='destination.wording', phase='fallback', error=exc)
                        finally:
                            execution_identity.reset(token)
                    r.destination_confirmation = render_confirmation(
                        r.outputs['request_parser'], value, wording)
                    r.history.append(dict(event='destination_confirmation',
                        source=value.destination_source, message=r.destination_confirmation))
                self._outcome(r, step, value,
                              question_drafts=state.get('question_drafts', ()) if step == 'request_parser' else ())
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
                if exc.pending_fields and all(i.code == "missing_required_field" for i in exc.issues):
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
                code = "output_schema_invalid" if isinstance(exc, ValidationError) else exc.code if isinstance(exc, ApplicationError) else "module_exception"
                message = "Output failed Pydantic validation" if isinstance(exc, ValidationError) else exc.message if isinstance(exc, ApplicationError) else f"Module raised {type(exc).__name__}"
                if step in {"planning_engine", "validator"}:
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
            if self._has_resolved_destination(r, request):
                return r.resolved_destination.model_copy(deep=True)
            conversation = r.destination_conversation
            context = dict(conversation=conversation.model_dump(mode='json'),
                delegated_candidate_ids=conversation.delegated_candidate_ids,
                can_ask_more=r.state.destination_round < r.state.max_destination_rounds,
                answers_history=[a.model_dump(mode='json') for a in r.answers_history],
                user_updates=r.user_updates)
            stage_input('destination_agent', {'request': request, 'context': context})
            return await c.destination_agent.select(request, context=context)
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
            stage_input('place_agent', {'request': request, 'destination': destination,
                'time_constraints': times, 'max_candidates': r.candidate_limit,
                'exclude_place_ids': r.exclude_place_ids})
            return await c.place_agent.find(request, destination, times, max_candidates=r.candidate_limit, exclude_place_ids=list(r.exclude_place_ids))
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
                                                   'score_weights': self.score_weights})
                return prepare_planning_handoff(r.state.trip_id, data, o['budget_module'],
                                                self.place_score_ceiling, self.score_weights)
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
        return BudgetInput(request=outputs['request_parser'], destination=outputs['destination_agent'],
                           time_constraints=outputs['constraint_planner'], places=outputs['place_agent'],
                           recommendation_report=run.recommendation_report)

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
        return bool(result and result.destination_source in {'USER', 'AGENT_DELEGATED'}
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
        data = request.model_dump()
        provenance = dict(source='user', evidence=raw)
        episode = r.state.destination_episode
        if episode:
            provenance['episode_id'] = episode.episode_id
            answered = next((a for a in reversed(r.answers_history)
                if a.episode_id == episode.episode_id and a.answer_raw == raw), None)
            if answered:
                provenance['question_id'] = answered.question_id
        if action == 'suggest_again' and not new_explicit:
            rejected = {region_key(c): c for c in conversation.rejected_candidates}
            rejected.update({region_key(c): c for c in conversation.candidates})
            if r.resolved_destination:
                selected = r.resolved_destination.selected_region
                rejected[region_key(selected)] = CandidateRegion(**selected.model_dump(),
                    reason='Người dùng muốn một điểm đến khác.')
            conversation.rejected_candidates = list(rejected.values())
            conversation.candidates = []
            data['destination'].update(selection_intent='USER_UNKNOWN', selection_authority='USER',
                destination_source=None, selection_mode='ambiguous', city=None,
                selection_provenance=provenance)
            clear_region_fields(data, [field for field in ('province', 'country')
                if data['meta']['field_sources'].get(f'destination.{field}') != 'user'])
            data['meta']['field_decisions']['destination.city'] = 'UNKNOWN'
        elif (conversation.phase != 'resolved' and conversation.candidates
              and delegates_destination(raw, destination_context=state.get('destination_choice_context', False))
              and not new_explicit):
            conversation.delegated_candidate_ids = [c.candidate_id for c in conversation.candidates]
            data['destination'].update(selection_intent='DELEGATE_SELECTION', selection_authority='AGENT',
                destination_source=None, selection_mode='implicit', city=None,
                selection_provenance=provenance)
        request = TripRequest.model_validate(data)
        if not self._has_resolved_destination(r, request):
            r.resolved_destination = None
            conversation.phase = 'consulting'
            conversation.decision_source = None
        return request

    def _destination_selection(self, r, value):
        value.require_canonical_recovery()
        request = r.outputs['request_parser']
        conversation = r.destination_conversation
        if self._has_resolved_destination(r, request) and value == r.resolved_destination:
            return value
        # Source/method in a model response are never authority evidence.
        value = DestinationResult.model_validate(value.model_dump() | dict(
            destination_source=None, selection_method=None))
        allowed = can_select(request.destination,
            delegated_candidate_ids=conversation.delegated_candidate_ids)
        if value.selection_status == 'selected' and allowed:
            candidate = next((c for c in conversation.candidates
                if region_key(c) == region_key(value.selected_region)
                and all(not getattr(c, field) or getattr(c, field) == getattr(value.selected_region, field)
                        for field in ('province', 'country'))), None)
            selected = authorize_selection(request, value,
                user_choice=request.destination.selection_intent == 'EXPLICIT' and candidate is not None,
                candidates=conversation.candidates,
                delegated_candidate_ids=conversation.delegated_candidate_ids)
            if selected.destination_source == 'USER' and candidate is not None:
                selected.selected_candidate_id = candidate.candidate_id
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
        if request.destination.selection_intent == 'EXPLICIT':
            if value.candidate_regions or value.selection_status == 'needs_user_choice':
                reject('Explicit destination verification cannot offer replacements')
            return value
        if value.selection_status == 'selected':
            # A premature model selection becomes an offer, never a decision.
            from hashlib import sha256
            candidates = list(value.candidate_regions)
            if not any(region_key(c) == region_key(value.selected_region) for c in candidates):
                candidates.append(CandidateRegion(**value.selected_region.model_dump(),
                    reason=value.selection_reason or 'Phù hợp với yêu cầu hiện có.',
                    candidate_id=sha256(region_key(value.selected_region).encode()).hexdigest()[:16],
                    rank=max((c.rank or 0 for c in candidates), default=0) + 1))
            value = DestinationResult.model_validate(value.model_dump() | dict(
                selection_status='needs_user_choice', selected_region=None, selected_candidate_id=None,
                candidate_regions=[c.model_dump() for c in candidates], missing_fields=[]))
        if value.selection_status == 'needs_user_choice':
            from hashlib import sha256
            rejected = {region_key(c) for c in conversation.rejected_candidates}
            candidates, seen = [], set()
            for candidate in sorted(value.candidate_regions, key=lambda c: c.rank or 10**6):
                key = region_key(candidate)
                if (key in rejected or key in seen
                        or not matches_region_constraints(request.destination, candidate)):
                    continue
                seen.add(key)
                if not candidate.city.strip() or not candidate.reason.strip():
                    reject('Destination candidate requires a city and a suitability reason')
                candidates.append(candidate.model_copy(update={
                    'candidate_id': sha256(key.encode()).hexdigest()[:16], 'rank': len(candidates) + 1}))
            value = DestinationResult.model_validate(value.model_dump() | dict(
                candidate_regions=[c.model_dump() for c in candidates],
                selection_status='needs_user_choice' if candidates else 'no_valid_candidate',
                selection_reason=value.selection_reason if candidates else
                    'Mình chưa tìm được điểm đến mới phù hợp với các yêu cầu hiện tại. '
                    'Bạn có thể bổ sung nhu cầu hoặc điều chỉnh yêu cầu để mình gợi ý tiếp.'))
            if candidates:
                conversation.candidates = deepcopy(candidates)
                conversation.candidate_batches.append(deepcopy(candidates))
                conversation.delegated_candidate_ids = []
                conversation.phase = 'awaiting_choice'
        return value

    def _ask_destination(self, r, spec, request, *, draft=None):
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
            if spec.constraint_proposal:
                from ai.orchestration.clarification_answers import read_path
                data = request.model_dump(mode='json')
                if any(read_path(data, path) != spec.constraint_proposal.current_values[path]
                       for path in spec.constraint_proposal.fields):
                    reject('Constraint proposal does not match the current request')
        StateMachine(r, self.persistence).issue_question(spec, request=request, draft=draft)

    def _outcome(self, r, step, value, *, question_drafts=()):
        sm, o = StateMachine(r), r.outputs
        blocking_fields = []
        if (step == 'request_parser' and not r.itinerary_requested
                and self._has_resolved_destination(r, value)):
            sm.update(status='clarifying', pending_questions=[], pending_fields=[])
            return
        if (step == 'request_parser' and value.destination.selection_intent != 'UNSPECIFIED'
                and not self._has_resolved_destination(r, value)):
            # Consultation can use a partial TripRequest. Destination Agent
            # decides whether any missing preference is useful before suggesting.
            return
        if step == 'request_parser' and value.destination.selection_intent == 'UNSPECIFIED':
            # Until the user chooses the kind of destination decision, trip
            # collection cannot be a prerequisite for this turn's action.
            blocking_fields = [path for path in value.missing_fields
                               if path.startswith('destination.')]
        elif step == 'request_parser' and self._has_resolved_destination(r, value):
            # Only executable itinerary inputs block planning here. Optional
            # collection fields remain in missing_fields for the UI and may be
            # requested later by a component that actually needs them.
            planning_fields = ('trip.start_date', 'trip.end_date',
                               'travelers.adults', 'travelers.children')
            for path in (*planning_fields, *r.trip_request_fields):
                if path not in value.missing_fields or path in r.destination_info_fields:
                    continue
                if (path in planning_fields
                        and getattr(getattr(value, path.split('.')[0]), path.split('.')[1]) is not None):
                    continue
                # An exhausted collection can plan with an approved default.
                # Its user decision remains UNASKED and missing_fields stays derived.
                group, name = path.split('.')
                if (r.state.clarification_round >= r.state.max_clarification_rounds
                        and value.meta.field_sources.get(path) == 'default'
                        and path in self.clarification_policy.default_table
                        and getattr(getattr(value, group), name) == self.clarification_policy.default_table[path]):
                    continue
                if path not in blocking_fields:
                    blocking_fields.append(path)
        if step == 'request_parser' and blocking_fields:
            from ai.orchestration.request_parser import collection_question
            draft = collection_question(value, fields=blocking_fields, drafts=question_drafts)
            asked_fields = draft['fields'] if draft else blocking_fields
            r.trip_request_fields = list(dict.fromkeys([*r.trip_request_fields, *asked_fields]))
            StateMachine(r, self.persistence).clarify(asked_fields, request=value, draft=draft)
        elif step == 'request_parser':
            required = [path for path in ('trip.start_date', 'trip.end_date',
                                         'travelers.adults', 'travelers.children')
                        if getattr(getattr(value, path.split('.')[0]), path.split('.')[1]) is None]
            if required:
                sm.cannot_plan(required)
            elif value.travelers.adults + value.travelers.children < 1:
                sm.fail(step, 'invalid_travelers', 'At least one traveler is required')
        elif step == "destination_agent":
            request = r.outputs['request_parser']
            if value.selection_status == 'selected' and value.destination_source in {'USER', 'AGENT_DELEGATED'}:
                # The destination can become resolved in this node. Apply the
                # same planning blockers used when it was resolved earlier.
                self._outcome(r, 'request_parser', request)
                return
            from ai.orchestration.clarification_questions import specifications, destination_draft
            specs = specifications(value)
            if not specs:
                sm.update(status='awaiting_relaxation', pending_questions=[], pending_fields=[])
                return
            if value.selection_status == 'needs_user_choice' and not can_offer_choice(request.destination):
                reject('Destination candidates require a consultation intent')
            self._ask_destination(r, specs[0], request, draft=destination_draft(value, specs[0]))
        elif step == "place_agent":
            if self.budget_agent is not None:
                return  # Carry shortages and unresolved places into the handoff.
            required = resolve_places(o["request_parser"].destination.must_visit, value)
            if not value or None in required.values():
                r.route_provider, r.route_reason = "place_agent", "empty_or_missing_required_places"
                r.candidate_limit = min(r.candidate_limit + 100, self.limits.max_candidates)
        elif step == "budget_module":
            if isinstance(value, BudgetEvaluation):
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
        elif step == "planning_engine":
            if value.status in {"infeasible", "partial"}:
                self._attempt(r, "infeasible", value.diagnostics.unsatisfied_constraints)
                if value.relaxation_suggestions:
                    sm.update(status="awaiting_relaxation")
                else:
                    r.route_reason = "infeasible_expand_candidates"
                    r.candidate_limit = min(r.candidate_limit + 100, self.limits.max_candidates)
            elif value.status == "error":
                self._attempt(r, "error", value.diagnostics.unsatisfied_constraints)
                sm.fail(step, "solver_error", "Engine reported error")
        elif step == "validator":
            self._attempt(r, "accepted" if value.is_valid and value.suggested_action == "accept" else "hard_violation", [v.type for v in value.violations])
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

    async def run_turn(self, request=None, *, current_date, previous=None, content=None,
                       parser=None, seed=None, workflow_id=None, episode_id=None,
                       question_id=None, expected_transitions=None, answer=None,
                       answer_raw=None, trip_id=None, request_id=None, legacy=False):
        if not current_diagnostic_identity().get('run_id'):
            # Direct/offline graph callers have no HTTP envelope. Give every
            # invocation its own run ID while keeping the public API unchanged.
            with diagnostic_scope(conversation_id='standalone', run_id=uuid4(),
                                  workflow_id=previous.state.request_id if previous else request_id,
                                  trip_id=trip_id):
                log_execution(step='run_turn', event_type='run_turn', phase='started',
                    result={'direct_graph_call': True, 'has_previous_run': previous is not None,
                            'user_input': content or answer_raw})
                try:
                    result = await self.run_turn(request, current_date=current_date, previous=previous,
                        content=content, parser=parser, seed=seed, workflow_id=workflow_id,
                        episode_id=episode_id, question_id=question_id,
                        expected_transitions=expected_transitions, answer=answer, answer_raw=answer_raw,
                        trip_id=trip_id, request_id=request_id, legacy=legacy)
                    log_execution(step='run_turn', event_type='run_turn', phase='completed',
                        result={'status': result.run.state.status if result.run else 'not_scheduled',
                                'error_code': result.error})
                    return result
                except Exception as exc:
                    log_execution(step='run_turn', event_type='run_turn', phase='failed',
                                  error=exc)
                    raise
        from ai.orchestration.turns import check_reference, TurnResult, StaleTurn, seed_after_failed
        from ai.orchestration.request_parser import empty_request
        from ai.orchestration.turns import ParsedTurn
        question = check_reference(previous, workflow_id=workflow_id, episode_id=episode_id,
            question_id=question_id, answer=answer, expected_transitions=expected_transitions)
        if previous and previous.state.status not in {'failed', 'completed'}:
            previous = previous.model_copy(deep=True)
            self._apply_destination_limit(previous)
        if answer is not None:
            if content is not None and content != answer.answer_raw:
                raise StaleTurn('Answer text differs from its reference')
            answer_raw = answer.answer_raw
        old = previous.outputs.get('request_parser') if previous else seed
        reply = None
        destination_action = answer.destination_action if answer else 'none'
        user_changed_fields = []
        # A plain chat reply still sees the current options. Explicit reference
        # validation above remains authoritative for API answer envelopes.
        parser_question = question or next((q for q in previous.pending_questions
            if q.status == 'open'), None) if previous else question
        destination_choice_context = bool(
            parser_question and parser_question.kind == 'destination_choice'
            or previous and parser_question is None
            and previous.destination_conversation.phase == 'awaiting_choice')
        option_id = selected_option(content or answer_raw, parser_question)
        if option_id:
            question = parser_question
        if content is not None:
            if parser is None:
                raise ValueError('Text turns require an extraction parser')
            base = (old or empty_request()).model_copy(deep=True)
            # A failed destination is never supplied as a candidate for reuse.
            if previous and previous.state.status == 'failed':
                base.destination = empty_request().destination
                for name in ('field_sources', 'field_confidences', 'field_decisions'):
                    setattr(base.meta, name, {k: v for k, v in getattr(base.meta, name).items()
                                             if not k.startswith('destination.')})
            parsed = (ParsedTurn(option_request(base, question, option_id), action='destination_selection') if option_id else
                      await parser(base, content, parser_question, previous))
            if parsed.error or parsed.request is None or not parsed.planning or parsed.action == 'information':
                log_execution(run_id=request_id, trip_id=trip_id, step='run_turn.completed',
                    result={'parsed_request': parsed.request or old or base,
                            'planning': parsed.planning, 'status': 'not_scheduled'},
                    error=parsed.error)
                return TurnResult(old or base, parsed.reply, parsed.error, parsed.planning, run=previous)
            request, reply = parsed.request, parsed.reply
            if parsed.action == 'destination_recommendation':
                from ai.orchestration.request_parser import recommendation_request
                request = recommendation_request(request, current_date=current_date)
            destination_action = parsed.destination_action
            if (parsed.action == 'destination_recommendation' and previous
                    and previous.resolved_destination and destination_action == 'none'):
                destination_action = 'suggest_again'
            user_changed_fields = parsed.changed_fields or []
            answer_raw = content
            if answer is None and request.destination.selection_intent == 'EXPLICIT':
                snapshot = question or parser_question
                if snapshot is not None and snapshot.kind == 'destination_choice':
                    matches = [option for option in snapshot.options
                               if area_key(option.city) == area_key(request.destination.city or '')]
                    if len(matches) == 1:
                        question = snapshot
                        answer = AnswerHistory(answer_id=uuid4(), question_id=question.question_id,
                            episode_id=question.episode_id, round=question.round, kind=question.kind,
                            asked_fields=question.fields, question=question.question, answer_raw=content,
                            resolved_fields=['destination.city'], declared_unknown_fields=[],
                            selected_option_id=matches[0].option_id)
        if request is None:
            raise ValueError('A structured request or text input is required')
        validate_trip_request(request.model_dump(mode='json'))
        if previous and previous.state.status == 'failed':
            if legacy or answer_raw is None:
                retained = previous.model_copy(deep=True)
                log_execution(run_id=retained.state.request_id, trip_id=retained.state.trip_id,
                    step='run_turn.completed', result={'run': retained, 'status': 'retained_failed'})
                return TurnResult(old, reply, run=retained)
            request = seed_after_failed(request if content is not None else old,
                                        request.destination, content or answer_raw)
            if self.persistence:
                request_id, episode, request = self.persistence.new_workflow_after_failed(previous, request)
                trip_id = previous.state.trip_id
            else:
                request_id, trip_id = uuid4(), previous.state.trip_id
            previous = None
        if not legacy and self.persistence:
            trip_id, request_id = self.persistence.prepare_turn(request, previous,
                trip_id=trip_id, request_id=request_id)
        # An unreferenced input is an edit. It may supersede an open question,
        # but a referenced response was already checked above and cannot escape it.
        if previous and not legacy and question is None and answer_raw is not None:
            previous = previous.model_copy(deep=True)
            if previous.pending_questions:
                if any(q.status == 'legacy' for q in previous.pending_questions):
                    raise StaleTurn('Legacy questions are read-only; start a new workflow')
                if self.persistence:
                    self.persistence.supersede_questions(previous)
                StateMachine(previous).update(pending_questions=[], pending_fields=[])
            if (previous.state.status == 'completed'
                    and not self._has_resolved_destination(previous, request)):
                if self.persistence:
                    episode = self.persistence.restart_completed_episode(previous, request)
                else:
                    episode = DestinationEpisode(episode_id=uuid4(), request_id=previous.state.request_id,
                        max_destination_rounds=self.clarification_policy.max_destination_rounds,
                        **request.destination.model_dump(include=set(SelectionPolicy.model_fields)))
                StateMachine(previous).update(destination_episode=episode, destination_round=0,
                    max_destination_rounds=episode.max_destination_rounds)
        raw = content or answer_raw or ''
        if (previous and previous.destination_conversation.phase != 'resolved'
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
            parsed_input=content is not None, canonical=not legacy,
            requested_action=parsed.action if content is not None else 'itinerary_planning',
            destination_action=destination_action,
            user_changed_fields=user_changed_fields,
            destination_choice_context=destination_choice_context,
            question_drafts=parsed.question_drafts if content is not None else ())
        value = run.outputs.get('request_parser', request)
        if run.pending_questions:
            messages = []
            for q in run.pending_questions:
                options = '\n'.join(f'{o.rank}. **{o.city}** — {o.reason}'
                    for o in sorted(q.options, key=lambda o: o.rank or 0))
                messages.append((options + '\n\n' if options else '') + q.question)
            reply = '\n\n'.join(messages)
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
        elif run.state.status == 'awaiting_relaxation' and run.explanation:
            reply = run.explanation
        elif run.state.status == 'awaiting_relaxation' and 'destination_agent' in run.outputs:
            reply = run.outputs['destination_agent'].selection_reason
        else:
            reply = reply or run.explanation or 'Đã ghi nhận yêu cầu.'
        if run.destination_confirmation:
            reply = run.destination_confirmation + ('\n\n' + reply if run.pending_questions
                or run.state.status in {'failed', 'awaiting_relaxation'} else '')
        return TurnResult(value, reply,
            'INVALID_ANSWER' if run.state.status == 'clarifying' and run.explanation else None,
            run=run)

    async def run(self, request: TripRequest, **kwargs):
        """Compatibility adapter; all scheduling remains in run_turn."""
        return (await self.run_turn(request, legacy=True, **kwargs)).run

    def _apply_destination_limit(self, run):
        """Rebind live configuration without resetting history or open questions."""
        maximum = self.clarification_policy.max_destination_rounds
        if run.state.max_destination_rounds == maximum:
            return
        episode = run.state.destination_episode
        if self.persistence:
            episode = self.persistence.configure_destination_limit(run, maximum)
        elif episode:
            episode = episode.model_copy(update={'max_destination_rounds': maximum})
        StateMachine(run).update(max_destination_rounds=maximum, destination_episode=episode)

    async def _execute(self, request: TripRequest, *, current_date: date, previous: GraphRun | None = None,
                  answer_raw: str | None = None, answer: AnswerHistory | None = None,
                  trip_id=None, request_id=None, parsed_input=False, canonical=False,
                  requested_action='itinerary_planning',
                  question_drafts=(), destination_action='none', user_changed_fields=(),
                  destination_choice_context=False):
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
        if previous and (previous.state.status == "failed" or answer_raw is None
                         and previous.state.status in {'completed', 'clarifying', 'awaiting_relaxation'}):
            return previous.model_copy(deep=True)
        r = previous.model_copy(deep=True) if previous else GraphRun(state=WorkflowState(
            request_id=request_id or uuid4(), trip_id=trip_id or uuid4(), status="parsing",
            current_step="request_parser", completed_steps=[], artifacts={}, clarification_round=0,
            max_clarification_rounds=self.clarification_policy.max_clarification_rounds,
            max_destination_rounds=self.clarification_policy.max_destination_rounds,
            pending_fields=[], retry_count=0))
        if requested_action == 'destination_recommendation':
            r.itinerary_requested = False
        elif requested_action in {'itinerary_planning', 'itinerary_modification'}:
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
        r.awaiting_final_resolve = False  # Historical claims never grant permission.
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
            if self.budget_agent is not None and answer_raw is None:
                if old is not None and request != old:
                    from ai.orchestration.turns import StaleTurn
                    raise StaleTurn('Changed input requires an explicit edit to the workflow')
                if 'budget_module' in r.outputs and not isinstance(r.outputs['budget_module'], BudgetEvaluation):
                    self._invalidate(r, 'budget_module')
                handoff = r.outputs.get('planning_input_builder')
                if isinstance(handoff, PlanningHandoff):
                    if handoff.place_score_ceiling != self.place_score_ceiling:
                        self._invalidate(r, 'place_agent')
                    elif handoff.score_weights != self.score_weights:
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
            # Parser owns changed user input; downstream artifacts are invalidated at entry.
            if answer_raw is not None:
                r.route_provider, r.route_reason = "request_parser", "user_update"
                r.exclude_place_ids = []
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
                parsed_input=parsed_input, question_drafts=list(question_drafts or ()),
                destination_action=destination_action, destination_input_applied=False,
                user_changed_fields=list(user_changed_fields),
                destination_choice_context=destination_choice_context),
                config={"recursion_limit": self.limits.max_transitions + 3})
        except NodeCancelledError as exc:
            # LangGraph must treat node-raised cancellation as a failure internally.
            # Restore the public cancellation contract only after graph cleanup has finished.
            if isinstance(exc.__cause__, asyncio.CancelledError):
                raise exc.__cause__
            raise
        result = state["run"]
        if self.persistence:
            self.persistence.sync(result)
            self.persistence.save_graph(result)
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
