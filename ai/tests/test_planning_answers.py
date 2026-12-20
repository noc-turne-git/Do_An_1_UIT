"""Natural language is interpreted by the agent; only issued action data can execute."""
import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from ai.agents.budget.contracts import PublishedPrice
from ai.agents.llm import MockLLMAdapter
from ai.orchestration.context import TurnContext
from ai.orchestration.orchestrator_contracts import PlanTripArgs
from ai.orchestration.planning_answers import model_question
from orchestrator_support import chat, planning_call
from test_budget_prices import published_payload
from test_interaction_graph import TODAY, start
from test_planning_handoff import build, graph_data


@pytest.fixture
def waiting_price(graph_data):
    components, budget = graph_data
    initial = budget.evaluate.side_effect
    tariff = PublishedPrice.model_validate(published_payload(requires_conditions=True))

    async def evaluate(data):
        output = await initial(data)
        item = output.places[0]
        item.published_price = tariff
        confirmation = data.price_selections.get(item.place_id)
        if not confirmation or not confirmation.conditions_confirmed:
            output = output.model_validate(output.model_dump() | {'diagnostics': [{
                'code': 'PRICE_UNAVAILABLE', 'severity': 'BLOCKER', 'required': True, 'group': 'FOOD',
                'role': 'lunch', 'place_ids': [item.place_id], 'facts_to_confirm': ['conditions_confirmed']}]})
        return output

    budget.evaluate.side_effect = evaluate
    graph = build(graph_data, interactions_enabled=True, require_destination_timezone=True)
    waiting = asyncio.run(start(graph))
    return graph, waiting, budget


def submit(graph, waiting, *script):
    question, = waiting.pending_questions
    llm = MockLLMAdapter(script)
    result = chat(graph, 'Hai đứa mình dùng dịch vụ như bạn mô tả nhé.', llm=llm,
                  previous=waiting, workflow_id=waiting.state.request_id,
                  question_id=question.question_id, episode_id=question.episode_id)
    return result, llm


def response(option='confirm_conditions', **kwargs):
    return planning_call(planning_response=dict(option_id=option, action_json=None), **kwargs)


def test_context_exposes_only_issued_choices_and_relevant_action_fields(waiting_price):
    _, waiting, _ = waiting_price
    question, = waiting.pending_questions
    context = TurnContext(content='Đồng ý', history=[], correlation_id='test', conversation_id=None,
                          current_date=TODAY, previous=waiting)
    issued = context.model_input()['active_question']['interaction']
    assert issued['issue'] == 'PRICE_FACTS'
    assert issued['options'][0]['option_id'] == 'confirm_conditions'
    assert all('action' not in option for option in issued['options'])
    assert issued['action_templates'][0]['selection'] == {
        'conditions_confirmed': 'boolean',
        'service_scope': 'string enum: ' + '|'.join(question.interaction['evidence']['service_scopes'])}
    assert 'question_id' not in issued and 'input_revision' not in issued


def test_agent_choice_resumes_budget_and_preserves_originating_output(waiting_price):
    graph, waiting, budget = waiting_price
    before = waiting.model_dump_json()
    result, llm = submit(graph, waiting, response())
    assert not result.error
    assert len(llm.requests) == 1
    assert result.run.interaction.input_revision == waiting.interaction.input_revision + 1
    assert result.run.answers_history[-1].interaction['option_id'] == 'confirm_conditions'
    assert result.run.state.artifacts.candidates_id == waiting.state.artifacts.candidates_id
    assert budget.evaluate.await_count == 2
    assert waiting.model_dump_json() == before
    assert graph.components.place_agent.find.await_count == 1


def test_invalid_option_returns_to_same_agent_once_without_executing_graph(waiting_price):
    graph, waiting, _ = waiting_price
    graph.run_turn = AsyncMock(wraps=graph.run_turn)
    result, llm = submit(graph, waiting, response('invented'), response(call_id='repair'))
    assert not result.error and len(llm.requests) == 2
    graph.run_turn.assert_awaited_once()
    feedback = llm.requests[1].messages[-1]['output']['validation_error']
    assert 'issued interaction options' in feedback
    assert llm.requests[1].messages[-2]['tool_calls'][0]['arguments']['planning_response']['option_id'] == 'invented'


def test_missing_typed_action_is_schema_feedback_to_the_originating_agent(waiting_price):
    graph, waiting, _ = waiting_price
    graph.run_turn = AsyncMock(wraps=graph.run_turn)
    result, llm = submit(graph, waiting, planning_call(), response(call_id='repair'))
    assert not result.error and len(llm.requests) == 2
    assert 'planning_response' in llm.requests[1].messages[-1]['output']['validation_error']
    graph.run_turn.assert_awaited_once()


def test_composer_gets_only_the_price_basis_of_accepted_selected_venues():
    from types import SimpleNamespace
    from ai.orchestration.plan_trip import accepted_price_basis
    from shared.contracts import PriceSnapshot

    def snapshot(attendees):
        return PriceSnapshot(source_status='ESTIMATED', evaluated_status='ESTIMATED', party_size=3,
            currency='VND', normalized_min=100, normalized_max=200, booking_cost=None,
            confidence=.5, source_urls=[], conditions=[], evidence={
                'price_status': 'ESTIMATED', 'price_min': 100, 'price_max': 200, 'confidence': .5,
                'price_selection': {'service_scope': 'main_dish_meal',
                                    'calculation_inputs': {'actual_attendees': attendees}}})

    selected, unused = snapshot(2), snapshot(3)
    before = selected.model_dump_json()
    itinerary = SimpleNamespace(days=[SimpleNamespace(activities=[SimpleNamespace(place_id='selected')])],
                                price_snapshots={'selected': selected, 'unused': unused})
    assert accepted_price_basis(itinerary, {'selected': 'Quán đã chọn'}) == [{
        'place': 'Quán đã chọn', 'party_size': 3, 'service_scope': 'main_dish_meal',
        'calculation_inputs': {'actual_attendees': 2}}]
    assert selected.model_dump_json() == before
    itinerary.price_snapshots = {}
    assert accepted_price_basis(itinerary, {}) == []


def test_exhausted_invalid_answer_retains_exact_snapshot(waiting_price):
    graph, waiting, _ = waiting_price
    before = waiting.model_dump_json()
    graph.run_turn = AsyncMock(wraps=graph.run_turn)
    result, llm = submit(graph, waiting, response('invented'), response('invented', call_id='repair'))
    assert result.error == 'INVALID_ANSWER' and len(llm.requests) == 2
    assert result.run == waiting and waiting.model_dump_json() == before
    graph.run_turn.assert_not_called()


def test_inconsistent_custom_action_is_rejected_before_writing_and_agent_can_repair(waiting_price):
    graph, waiting, _ = waiting_price
    question, = waiting.pending_questions
    action = question.interaction['options'][0]['action'] | {'place_id': 'foreign-place'}
    before = waiting.model_dump_json()
    result, llm = submit(graph, waiting,
        planning_call(planning_response=dict(option_id=None, action_json=json.dumps(action))),
        response(call_id='repair'))
    assert not result.error and len(llm.requests) == 2
    assert 'tariff' in llm.requests[1].messages[-1]['output']['validation_error']
    assert waiting.model_dump_json() == before


def test_custom_price_confirmation_uses_only_supplied_facts(waiting_price):
    graph, waiting, _ = waiting_price
    question, = waiting.pending_questions
    action = question.interaction['options'][0]['action']
    result, llm = submit(graph, waiting, planning_call(planning_response={
        'option_id': None, 'action_json': json.dumps(action)}))
    assert not result.error and len(llm.requests) == 1
    accepted = result.run.answers_history[-1].interaction
    assert accepted['action'] == action and accepted['option_id'] is None


def test_planning_actions_cannot_be_mixed_with_trip_edits():
    with pytest.raises(ValueError, match='mixed'):
        PlanTripArgs(action='itinerary_planning', changes=[{
            'path': 'budget.amount', 'value_json': '1', 'decision': 'SPECIFIED'}],
            planning_response={'option_id': 'confirm_conditions'})


def test_empty_tariff_list_does_not_offer_an_invented_index(waiting_price):
    _, waiting, _ = waiting_price
    question = waiting.pending_questions[0].model_copy(deep=True)
    question.interaction['evidence']['fact_keys'] = ['service_scope', 'rate_index']
    question.interaction['evidence']['rate_indexes'] = []
    template = model_question(question)['action_templates'][0]
    assert 'rate_index' not in template['selection']
