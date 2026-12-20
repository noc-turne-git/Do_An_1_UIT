"""The sole chat orchestration entry. AgentHarness owns the tool-calling loop."""
from ai.agents.contracts import AgentContext, AgentDefinition, ExecutionLimits
from ai.agents.destination.agent import CatalogDestinationAgent
from ai.agents.destination.catalog import AREA_CITIES
from ai.agents.llm import ToolCall
from ai.agents.runtime.factory import create_agent_harness
from ai.logging import log_execution, trace_span
from ai.orchestration.business_tools import business_tools, ChatToolPolicy
from ai.orchestration.clarification_answers import exact_trip_answer
from ai.orchestration.context import TurnContext
from ai.orchestration.orchestrator_contracts import FinishDecision, PlanTripArgs
from ai.orchestration.plan_trip import PlanTripService, PlanTripTool
from ai.orchestration.response_router import route_response
from ai.prompts.orchestrator import DESTINATION_PROMPT, PROMPT


async def orchestrate(settings, graph, *, llm=None, composer_llm=None, **kwargs):
    with trace_span('context_manager'):
        context = TurnContext(**kwargs)
        args = None if context.saved_pace_requires_profile else exact_trip_answer(context)
        if context.destination_option_id is not None:
            args = PlanTripArgs(action='destination_selection', changes=[],
                                selected_option_id=context.destination_option_id)
        continuation = ToolCall(id=f'answer_{context.question_id.hex}', name='plan_trip',
                                arguments=args.model_dump(mode='json')) if args else None
        model_input = context.model_input()
        available = None
        catalog = graph.components.destination_agent
        if (not context.previous and not context.request_id and isinstance(catalog, CatalogDestinationAgent)):
            # These are schema IDs. Live availability is checked only when a
            # destination tool executes, so greetings do not query the catalog.
            available = set(AREA_CITIES)
            conversation = context.consultation.conversation if context.consultation else None
            excluded = {c.candidate_id for c in conversation.rejected_candidates} if conversation else set()
            model_input['available_destinations'] = {key: AREA_CITIES[key] for key in sorted(available - excluded)}
        log_execution(step='context_manager', event_type='chat.context', phase='prepared',
            result={'context': model_input, 'reason_code': 'validated_turn_references',
                    'decision_source': 'question_binding' if continuation else 'llm'})
    tool = PlanTripTool(PlanTripService(graph), context, available=available)
    registry = business_tools(tool.execute, timeout=settings.execution_timeout(settings.plan_trip_timeout_seconds),
                              recommend_destination=tool.recommend if available is not None else None)
    definition = AgentDefinition(name='llm_orchestrator', description='Select and coordinate travel tools',
        system_prompt=PROMPT + (DESTINATION_PROMPT if available is not None else ''), output_schema=FinishDecision,
        allowed_tools={entry.name for entry in registry.list()},
        limits=ExecutionLimits(max_steps=4, max_tool_calls=3, max_retries=1, max_validation_retries=1,
            timeout=settings.execution_timeout(settings.orchestrator_timeout_seconds), tool_timeout=settings.execution_timeout(settings.plan_trip_timeout_seconds),
            llm_timeout=settings.execution_timeout(settings.llm_timeout_seconds)))
    harness = create_agent_harness(definition, settings, tools=registry, llm=llm)
    try:
        with trace_span('llm_orchestrator'):
            agent = await harness.run(definition, AgentContext(request_id=context.correlation_id,
                conversation_id=context.conversation_id, input_data=model_input),
                tool_policy=ChatToolPolicy(), initial_tool_call=continuation)
    finally:
        if llm is None and hasattr(harness.llm, 'aclose'):
            await harness.llm.aclose()
    with trace_span('response_router'):
        turn = await route_response(settings, context, agent, tool, composer_llm=composer_llm)
    log_execution(step='response_router', event_type='chat.response', phase='completed',
        input={'decision': agent.output, 'result': tool.result}, result={
            'tool_status': turn.tool_status, 'reply': turn.reply}, error=turn.error)
    return turn
