"""Read-only final wording. No planning tools or pending-question instructions."""
from ai.agents.contracts import AgentContext, AgentDefinition, AgentStatus, ExecutionLimits
from ai.agents.runtime.factory import create_agent_harness
from ai.orchestration.orchestrator_contracts import ComposerOutput, PlaceAnswerOutput
from ai.schemas.place_contracts import PlaceBatchResult
from ai.schemas.analysis_tools import AnalyzeItineraryResult
from ai.schemas.cost_tools import EstimatePlaceCostResult
from ai.tools.itinerary.result import without_schedule
from ai.prompts.composer import ANALYSIS_PROMPT, BATCH_PLACE_ANSWER_PROMPT, PLACE_ANSWER_PROMPT, PROMPT, WEB_PRICE_PROMPT
from ai.logging import traced


def _web_price_facts(result):
    # Both lists follow the order of the request.
    items = [item for item in result.items if item.missing == 'web_price']
    return dict(party=result.party.model_dump(mode='json', exclude={'source'}),
                visit_date=result.context.visit_date.isoformat() if result.context.visit_date else None,
                room_count=result.context.room_count,
                places=[dict(evidence.model_dump(mode='json', exclude={'query'}), nights=item.nights, meals=item.meals)
                        for item, evidence in zip(items, result.web_prices, strict=True)])


@traced('llm_composer')
async def compose(settings, context, *, purpose, result=None, response_instruction='', place_details=None,
                  itinerary=None, llm=None):
    """``itinerary`` is the schedule shown in this turn's own card, so its daily rows are not sent."""
    is_place_answer = place_details is not None
    batch = isinstance(place_details, PlaceBatchResult)
    is_analysis = isinstance(result, AnalyzeItineraryResult)
    is_web_price = isinstance(result, EstimatePlaceCostResult)
    timeout = settings.execution_timeout(settings.composer_timeout_seconds)
    prompt = WEB_PRICE_PROMPT if is_web_price else ANALYSIS_PROMPT if is_analysis else BATCH_PLACE_ANSWER_PROMPT if batch else PLACE_ANSWER_PROMPT if is_place_answer else PROMPT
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
    elif is_web_price:
        data = dict(purpose=purpose, response_instruction=response_instruction, status=result.status,
                    facts=_web_price_facts(result), warnings=[])
    else:
        data = dict(purpose=purpose, response_instruction=response_instruction,
                    status=result.status if result else None, facts=result.facts if result else {},
                    warnings=result.warnings if result else [])
        if itinerary is not None:
            data.update(facts=without_schedule(data['facts'], itinerary), itinerary_card=True)

    def cites_a_source(output):
        if not any(source.url in output.text for evidence in result.web_prices for source in evidence.sources):
            raise ValueError('A web price answer must link at least one URL from sources, copied exactly')

    try:
        response = await harness.run(definition, AgentContext(request_id=context.correlation_id,
            conversation_id=context.conversation_id, input_data=data),
            validate_output=cites_a_source if is_web_price else None)
        if response.status == AgentStatus.SUCCESS:
            text = response.output.text
            return text
        return None
    finally:
        if llm is None and hasattr(harness.llm, 'aclose'):
            await harness.llm.aclose()
