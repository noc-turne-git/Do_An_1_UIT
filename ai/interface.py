"""Stable in-process entry points used by the API; no FastAPI or database imports."""
from ai.orchestration.graph_workflow import GraphLimits, GraphRun, LangGraphOrchestrator
from ai.orchestration.mock_workflow import fixture, mock_components
from ai.orchestration.request_parser import empty_request, parse_turn as _parse_turn
from ai.orchestration.workflow_state import WorkflowRun
from uuid import uuid4
from ai.logging import current_diagnostic_identity, diagnostic_scope, log_execution, traced
from shared.validation import validate_trip_request
from ai.orchestration.clarification_policy import ClarificationPolicy
from ai.orchestration.turns import ParsedTurn, TurnResult, StaleTurn


def get_clarification_policy(settings) -> ClarificationPolicy:
    """Export validated configuration without applying defaults or routing a run."""
    return settings.build_clarification_policy()


async def plan_handoff(handoff, *, weights, optimization, solver_config,
                       travel_time_matrix=None, travel_distance_matrix=None, routing_provider=None,
                       interest_types=None):
    """Continue a handoff with supplied or locally estimated routes and validate the plan."""
    from ai.planning.engine import CPSATPlanningEngine
    from ai.planning.handoff_adapter import build_planning_input
    from ai.planning.validator import ItineraryValidator

    planning = build_planning_input(
        handoff, travel_time_matrix=travel_time_matrix, travel_distance_matrix=travel_distance_matrix,
        routing_provider=routing_provider, weights=weights, optimization=optimization, solver_config=solver_config,
        interest_types=interest_types,
    )
    itinerary = await CPSATPlanningEngine().plan(planning)
    validation = await ItineraryValidator().validate(itinerary, planning)
    return itinerary, validation


async def recommend_places(settings, trip_request, *, google_usage_counter=None, place_catalog=None):
    """Run Recommendation B directly from a structured TripRequest."""
    from ai.agents.destination.agent import ExplicitDestinationAgent
    from ai.agents.recommendation.agent import GoogleRecommendationAgent
    from ai.planning.constraint_planner import DeterministicConstraintPlanner
    from ai.orchestration.destination_timezone import apply_destination_timezone
    from shared.contracts import TripRequest

    request = TripRequest.model_validate(trip_request)
    validate_trip_request(request.model_dump(mode="json"))
    destination = await ExplicitDestinationAgent().select(request)
    request = apply_destination_timezone(request, destination.selected_region)
    windows = await DeterministicConstraintPlanner().build(
        request, destination, defaults=fixture("planner_defaults"))
    return await GoogleRecommendationAgent(settings, google_usage_counter, catalog=place_catalog).find(
        request, destination, windows, max_candidates=settings.graph_max_candidates,
        exclude_place_ids=[])


def build_orchestrator(settings, *, persistence=None, clarification_policy=None,
                       google_usage_counter=None, place_catalog=None, stop_after=None, budget_agent=None,
                       execute_handoff=False):
    policy = clarification_policy or get_clarification_policy(settings)
    if settings.agent_runtime_enabled:
        from ai.agents.adapters.mock import runtime_mock_components
        components = runtime_mock_components()
    else:
        components = mock_components()
    if settings.llm_provider != 'mock':
        from ai.agents.destination.agent import DestinationAgent
        components.destination_agent = DestinationAgent(settings)
    if settings.place_recommendation_enabled:
        from ai.agents.destination.agent import CatalogDestinationAgent, ExplicitDestinationAgent
        from ai.agents.recommendation.agent import GoogleRecommendationAgent
        from shared.errors import ApplicationError
        if place_catalog is None and google_usage_counter is None:
            raise ApplicationError("places_db_not_configured", "Recommendation B requires the place catalog")
        components.place_agent = GoogleRecommendationAgent(settings, google_usage_counter, catalog=place_catalog)
        consultation = components.destination_agent
        components.destination_agent = (
            CatalogDestinationAgent(settings, place_catalog, wording=consultation)
            if place_catalog is not None else ExplicitDestinationAgent(unresolved=consultation))
    defaults = fixture('planner_defaults')
    if execute_handoff:
        from ai.planning.meal_requirements import MEAL_POLICY

        defaults["activity_start"] = "08:00"
        defaults["meal_windows"] = [meal.model_dump() for meal in MEAL_POLICY.values()]
    return LangGraphOrchestrator(components, defaults=defaults,
        clarification_policy=policy, persistence=persistence,
        require_destination_timezone=settings.place_recommendation_enabled, stop_after=stop_after,
        budget_agent=budget_agent, score_weights=settings.score_aggregation_weights,
        execute_handoff=execute_handoff,
        interactions_enabled=settings.planning_interactions_enabled, interactions_account_only=True,
        search_limits=settings.planning_search_limits,
        place_score_ceiling=sum(settings.place_score_weights) + settings.place_score_must_visit_bonus,
        limits=GraphLimits(**{name: getattr(settings, 'graph_' + name)
            for name in GraphLimits.model_fields}))


async def parse_turn(settings, **kwargs):
    validate_trip_request(kwargs['previous'].model_dump(mode='json'))
    run_id = kwargs.get('request_id')
    try:
        request, reply, error = await _parse_turn(settings, **kwargs)
        if request is not None:
            validate_trip_request(request.model_dump(mode='json'))
        log_execution(run_id=run_id, step='request_parser', event_type='parser.turn', phase='completed',
            input=kwargs, result={'status': request.meta.parser_status if request else 'error',
                                   'request': request, 'reply': reply}, error=error)
        return request, reply, error
    except Exception as exc:
        log_execution(run_id=run_id, step='request_parser', event_type='parser.turn', phase='failed',
                      input=kwargs, error=exc)
        raise


async def run_turn(settings, *, graph=None, history=(), conversation_id=None,
                   correlation_id=None, **kwargs):
    """Shared chat/graph entry; extraction never issues questions or writes history."""
    graph = graph or build_orchestrator(settings)
    correlation_id = correlation_id or str(uuid4())
    @traced('parser')
    async def extract(previous, content, question, workflow):
        try:
            return await _parse_turn(settings, previous=previous, content=content,
                history=list(history), request_id=correlation_id, conversation_id=conversation_id,
                extraction_only=True,
                pending_question=question.model_dump(mode='json') if question else None,
                workflow_context=(workflow.state.model_dump(mode='json') | {
                    'destination_conversation': workflow.destination_conversation.model_dump(mode='json')}
                    if workflow else None))
        except Exception:
            return ParsedTurn(None, error='PARSER_ERROR')
    # A workflow/request can span many user turns. Generate a distinct run ID
    # here, before parser and graph work begin, and retain the workflow ID as a
    # separate field in events emitted once the graph resolves it.
    trace_run_id = current_diagnostic_identity().get('run_id') or uuid4()
    with diagnostic_scope(conversation_id=conversation_id, run_id=trace_run_id,
                          request_id=correlation_id, transport='chat'):
        log_execution(event_type='run_turn', phase='started', step='run_turn',
                      input={'conversation_history': list(history),
                              'user_input': kwargs.get('content'),
                              'expected_transitions': kwargs.get('expected_transitions'),
                              'previous_run': kwargs.get('previous'),
                              'seed': kwargs.get('seed'),
                              'has_previous_run': kwargs.get('previous') is not None})
        try:
            result = await graph.run_turn(parser=extract, **kwargs)
            # Transport code commits after this scope has exited; carry the
            # generated diagnostic ID without changing the public response.
            result.diagnostic_run_id = str(trace_run_id)
            log_execution(event_type='run_turn', phase='completed', step='run_turn', result={
                'planning': result.planning, 'error': result.error,
                'workflow_status': result.run.state.status if result.run else None,
                'workflow_id': result.run.state.request_id if result.run else None,
                'parsed_request': result.request, 'assistant_reply': result.reply,
                'workflow_run': result.run})
            return result
        except Exception as exc:
            log_execution(event_type='run_turn', phase='failed', step='run_turn',
                          error=exc)
            raise
