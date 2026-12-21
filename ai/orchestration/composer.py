"""Read-only final wording. No planning tools or pending-question instructions."""
from ai.agents.contracts import AgentContext, AgentDefinition, AgentStatus, ExecutionLimits
from ai.agents.runtime.factory import create_agent_harness
from ai.orchestration.context_builder import ContextBuilder
from ai.orchestration.orchestrator_contracts import ComposerOutput, PlaceAnswerOutput
from ai.schemas.place_contracts import PlaceBatchResult
from ai.prompts.composer import BATCH_PLACE_ANSWER_PROMPT, PLACE_ANSWER_PROMPT, PROMPT
from ai.logging import traced


@traced('llm_composer')
async def compose(settings, context, *, purpose, result=None, focus='', place_details=None, llm=None):
    timeout = settings.execution_timeout(settings.composer_timeout_seconds)
    is_place_answer = place_details is not None
    batch = isinstance(place_details, PlaceBatchResult)
    memory = context.memory if purpose == 'information' and result is None and not is_place_answer else None
    prompt = BATCH_PLACE_ANSWER_PROMPT if batch else PLACE_ANSWER_PROMPT if is_place_answer else PROMPT
    definition = AgentDefinition(name='llm_composer', description='Compose the user-facing response',
        system_prompt=prompt,
        output_schema=PlaceAnswerOutput if is_place_answer and not batch else ComposerOutput,
        limits=ExecutionLimits(max_steps=1, max_tool_calls=0, max_retries=0, max_validation_retries=int(is_place_answer),
                               timeout=timeout, llm_timeout=timeout,
                               max_model_context_tokens=settings.chat_model_context_tokens))
    harness = create_agent_harness(definition, settings, llm=llm)
    if batch:
        data = dict(purpose=purpose, focus=place_details.answer_focus, facts=[
            item.result.model_dump(mode='json', include={'place', 'requested_fields', 'missing_fields', 'warnings'})
            for item in place_details.items if item.result.status == 'FOUND'
        ])
    elif is_place_answer:
        data = dict(purpose=purpose, focus=place_details.answer_focus,
                    facts=place_details.model_dump(mode='json', exclude_none=True,
                        include={'place', 'requested_fields', 'missing_fields', 'warnings'}))
    else:
        data = dict(purpose=purpose, user_text=context.content, focus=focus,
                    history=context.history[-4:] if result is None and memory is None else [],
                    status=result.status if result else None, facts=result.facts if result else {},
                    warnings=result.warnings if result else [])
    builder = ContextBuilder.for_limits(definition.limits)

    async def prepare_request(request, input_index):
        prepared, full_bytes, sequences, sections = builder.build(request, input_index, memory)
        builder.trace(prepared, agent=definition.name, full_bytes=full_bytes,
                      sequences=sequences, sections=sections, memory=memory)
        return prepared

    try:
        response = await harness.run(definition, AgentContext(request_id=context.correlation_id,
            conversation_id=context.conversation_id, input_data=data),
            prepare_request=prepare_request if memory is not None else None)
        if response.status == AgentStatus.SUCCESS:
            text = response.output.text
            return text if is_place_answer else text.strip()
        return None
    finally:
        if llm is None and hasattr(harness.llm, 'aclose'):
            await harness.llm.aclose()
