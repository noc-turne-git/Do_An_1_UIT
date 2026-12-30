"""Retain each read result and the existing display when a turn uses several tools."""
from types import SimpleNamespace

from ai.agents.contracts import AgentResult, AgentStatus
from ai.orchestration.composer import compose
from ai.orchestration.tool_policy import ChatToolPolicy
from ai.schemas.travel_information import TravelInformationResult
from ai.workflows.turns import TurnResult


CARD_TOOLS = {'get_place_details', 'estimate_place_cost'}


def join_sections(sections):
    """Join (text, is_card) pairs. The chat draws a card only when it starts its own section."""
    reply, after_card = '', False
    for text, is_card in sections:
        if not text:
            continue
        if reply:
            reply += '\n\n---\n\n' if is_card or after_card else '\n\n'
        reply += text
        after_card = is_card
    return reply


async def route_tool_results(settings, context, agent, tool, *, composer_llm=None):
    from ai.orchestration.response_router import _error_message, _route, route_response

    turn = TurnResult(context.request, run=context.previous, consultation=context.consultation, planning=False)
    # Rejected attempts remain in the trace and are never presented as facts.
    policy = ChatToolPolicy()
    results = [result for result in agent.tool_results if not policy.validation_rejected(result)]
    sections, facts, statuses = [], [], []
    compose_at = None
    for result in results:
        travel = (TravelInformationResult.model_validate(result.output)
                  if result.tool_name == 'get_travel_information' and not result.error else None)
        child = await route_response(settings, context,
            AgentResult(status=AgentStatus.SUCCESS, terminal_tool_result=result), tool,
            travel_result=travel, render_only=True)
        statuses.append(child.tool_status)
        turn.error = turn.error or child.error
        if child.place_lookup is not None:
            if turn.place_lookup is not None:
                # Keep the most recent displayed lookup, plus independent cost/search context.
                child.place_lookup = child.place_lookup.model_copy(update={
                    'cost': child.place_lookup.cost or turn.place_lookup.cost,
                    'search': child.place_lookup.search or turn.place_lookup.search})
            turn.place_lookup = child.place_lookup
        turn.route_result = child.route_result or turn.route_result
        turn.search_results = child.search_results or turn.search_results
        turn.memory_catalog_evidence += child.memory_catalog_evidence
        successful = not child.error and child.tool_status in {'COMPLETED', 'FOUND', 'PARTIAL'}
        needs_wording = successful and (result.tool_name in {'get_travel_information', 'analyze_itinerary'}
            or result.tool_name == 'get_place_details' and result.output.get('answer_focus'))
        if successful:
            facts.append({'tool_name': result.tool_name, 'call_id': result.call_id,
                          'result': policy.model_result(result).output, 'displayed_separately': not needs_wording
                          or result.tool_name == 'get_place_details'})
        if needs_wording and agent.output is not None:
            if compose_at is None:
                compose_at = len(sections)
                sections.append(('', False))
            if result.tool_name != 'get_place_details':
                continue
        if child.reply:
            sections.append((child.reply, result.tool_name in CARD_TOOLS))
    turn.tool_status = ('COMPLETED' if all(status in {'COMPLETED', 'FOUND'} for status in statuses)
                        else statuses[0] if len(set(statuses)) == 1 else 'PARTIAL')
    if compose_at is not None:
        response = SimpleNamespace(status='COMPLETED', facts={'tool_results': facts}, warnings=[])
        answer = await compose(settings, context, purpose='tool_results', result=response,
            response_instruction=agent.output.response_instruction, llm=composer_llm)
        if not answer:
            turn.error = 'COMPOSER_FAILED'
            answer = _error_message(turn.error)
        sections[compose_at] = (answer, False)
    turn.reply = join_sections(sections)
    _route('tool_results', turn.error or turn.tool_status, tool_count=len(results),
           composer_skipped=compose_at is None)
    return turn
