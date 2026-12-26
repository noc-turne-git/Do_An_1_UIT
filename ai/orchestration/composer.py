"""Read-only final wording. No planning tools or pending-question instructions."""
from ai.agents.contracts import AgentContext, AgentDefinition, AgentStatus, ExecutionLimits
from ai.agents.runtime.factory import create_agent_harness
from ai.orchestration.orchestrator_contracts import ComposerOutput, PlaceAnswerOutput
from ai.schemas.place_contracts import PlaceBatchResult
from ai.schemas.analysis_tools import AnalyzeItineraryResult
from ai.prompts.composer import ANALYSIS_PROMPT, BATCH_PLACE_ANSWER_PROMPT, PLACE_ANSWER_PROMPT, PROMPT
from ai.logging import traced


@traced('llm_composer')
async def compose(settings, context, *, purpose, result=None, response_instruction='', place_details=None, llm=None):
    is_place_answer = place_details is not None
    batch = isinstance(place_details, PlaceBatchResult)
    is_analysis = isinstance(result, AnalyzeItineraryResult)
    # Weighing a whole itinerary takes longer than wording a result, so it gets the regular model limit.
    timeout = settings.execution_timeout(max(settings.composer_timeout_seconds, settings.llm_timeout_seconds)
                                         if is_analysis else settings.composer_timeout_seconds)
    prompt = ANALYSIS_PROMPT if is_analysis else BATCH_PLACE_ANSWER_PROMPT if batch else PLACE_ANSWER_PROMPT if is_place_answer else PROMPT
    definition = AgentDefinition(name='llm_composer', description='Compose the user-facing response',
        system_prompt=prompt,
        output_schema=PlaceAnswerOutput if is_place_answer and not batch else ComposerOutput,
        limits=ExecutionLimits(max_steps=1, max_tool_calls=0, max_retries=0, max_validation_retries=1,
                               timeout=timeout, llm_timeout=timeout,
                               max_model_context_tokens=settings.chat_model_context_tokens))
    harness = create_agent_harness(definition, settings, llm=llm)
    if batch:
        data = dict(purpose=purpose, response_instruction=place_details.answer_focus, status='FOUND', warnings=[], facts=[
            item.result.model_dump(mode='json', include={'place', 'requested_fields', 'missing_fields', 'warnings'})
            for item in place_details.items if item.result.status == 'FOUND'
        ])
    elif is_place_answer:
        data = dict(purpose=purpose, response_instruction=place_details.answer_focus, status=place_details.status, warnings=place_details.warnings,
                    facts=place_details.model_dump(mode='json', exclude_none=True,
                        include={'place', 'requested_fields', 'missing_fields', 'warnings'}))
    elif is_analysis:
        # The server's identifiers have no meaning for the reader.
        data = dict(purpose=purpose, response_instruction=response_instruction, status=result.status, warnings=[],
                    **result.model_dump(mode='json', exclude_none=True,
                                        include={'facts', 'findings', 'suggestions', 'limitations'}))
    else:
        data = dict(purpose=purpose, response_instruction=response_instruction,
                    status=result.status if result else None, facts=result.facts if result else {},
                    warnings=result.warnings if result else [])
    try:
        response = await harness.run(definition, AgentContext(request_id=context.correlation_id,
            conversation_id=context.conversation_id, input_data=data))
        if response.status == AgentStatus.SUCCESS:
            text = response.output.text
            return text
        return None
    finally:
        if llm is None and hasattr(harness.llm, 'aclose'):
            await harness.llm.aclose()
