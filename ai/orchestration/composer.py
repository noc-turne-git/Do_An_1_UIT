"""Read-only final wording. No planning tools or pending-question instructions."""
from ai.agents.contracts import AgentContext, AgentDefinition, AgentStatus, ExecutionLimits
from ai.agents.runtime.factory import create_agent_harness
from ai.orchestration.orchestrator_contracts import ComposerOutput
from ai.prompts.composer import PROMPT
from ai.logging import traced


@traced('llm_composer')
async def compose(settings, context, *, purpose, result=None, focus='', llm=None):
    timeout = settings.execution_timeout(settings.composer_timeout_seconds)
    definition = AgentDefinition(name='llm_composer', description='Compose the user-facing response',
        system_prompt=PROMPT, output_schema=ComposerOutput,
        limits=ExecutionLimits(max_steps=1, max_tool_calls=0, max_retries=0,
                               timeout=timeout, llm_timeout=timeout))
    harness = create_agent_harness(definition, settings, llm=llm)
    data = dict(purpose=purpose, user_text=context.content, focus=focus,
                history=context.history[-4:] if not result else [],
                status=result.status if result else None, facts=result.facts if result else {},
                warnings=result.warnings if result else [])
    try:
        response = await harness.run(definition, AgentContext(request_id=context.correlation_id,
            conversation_id=context.conversation_id, input_data=data))
        if response.status == AgentStatus.SUCCESS:
            return response.output.text.strip()
        return None
    finally:
        if llm is None and hasattr(harness.llm, 'aclose'):
            await harness.llm.aclose()
