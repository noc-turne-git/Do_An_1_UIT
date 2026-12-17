"""The sole chat orchestration entry. AgentHarness owns the tool-calling loop."""
from ai.agents.contracts import AgentContext, AgentDefinition, ExecutionLimits
from ai.agents.llm import ToolCall
from ai.agents.runtime.factory import create_agent_harness
from ai.logging import log_execution, trace_span
from ai.orchestration.business_tools import business_tools, ChatToolPolicy
from ai.orchestration.clarification_answers import exact_trip_answer
from ai.orchestration.context import TurnContext
from ai.orchestration.orchestrator_contracts import FinishDecision
from ai.orchestration.plan_trip import PlanTripService, PlanTripTool
from ai.orchestration.response_router import route_response
from ai.prompts.orchestrator import PROMPT


async def orchestrate(settings, graph, *, llm=None, composer_llm=None, **kwargs):
    with trace_span('context_manager'):
        context = TurnContext(**kwargs)
        args = exact_trip_answer(context)
        continuation = ToolCall(id=f'answer_{context.question_id.hex}', name='plan_trip',
                                arguments=args.model_dump(mode='json')) if args else None
        model_input = context.model_input()
        log_execution(step='context_manager', event_type='chat.context', phase='prepared',
            result={'context': model_input, 'reason_code': 'validated_turn_references',
                    'decision_source': 'question_binding' if continuation else 'llm'})
    tool = PlanTripTool(PlanTripService(graph), context)
    registry = business_tools(tool.execute, timeout=settings.plan_trip_timeout_seconds)
    definition = AgentDefinition(name='llm_orchestrator', description='Select and coordinate travel tools',
        system_prompt=PROMPT, output_schema=FinishDecision,
        allowed_tools={entry.name for entry in registry.list()},
        limits=ExecutionLimits(max_steps=4, max_tool_calls=3, max_retries=1, max_validation_retries=1,
            timeout=settings.orchestrator_timeout_seconds, tool_timeout=settings.plan_trip_timeout_seconds,
            llm_timeout=settings.llm_timeout_seconds))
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
