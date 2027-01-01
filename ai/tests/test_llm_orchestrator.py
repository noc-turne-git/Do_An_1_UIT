"""Exercise the full tool-calling boundary with deterministic offline providers."""
from unittest.mock import AsyncMock
import asyncio

import pytest

from ai.agents.llm import MockLLMAdapter
from ai.agents.llm.openai import strict_schema
from ai.config import AISettings
from ai.tools.registry import business_tools
from ai.orchestration.orchestrator_contracts import ComposerOutput, FinishDecision
from ai.workflows.planning.graph_workflow import GraphRun
from orchestrator_support import change, chat, finish, planning_call
from shared.contracts import TripRequest
from test_destination_resolution import request
from test_graph_workflow import workflow


def test_provider_schemas_are_closed_and_route_tool_is_registered():
    tools = business_tools(AsyncMock(), timeout=1, get_place_details=AsyncMock(),
                           estimate_route=AsyncMock()).list()
    assert [t.name for t in tools if hasattr(t, 'handler')] == ['plan_trip', 'get_place_details', 'estimate_route']
    details = next(t for t in tools if t.name == 'get_place_details')
    assert details.side_effects is False
    assert {t.name for t in tools if not hasattr(t, 'handler')} == {'search_places', 'estimate_place_cost'}
    for model in [t.input_schema for t in tools] + [FinishDecision, ComposerOutput]:
        schema = strict_schema(model.model_json_schema())
        assert schema['additionalProperties'] is False
        assert set(schema['required']) == set(schema['properties'])


def test_route_mode_follow_up_keeps_the_previous_ordered_places_in_context():
    history = [
        {'role': 'user', 'content': 'Từ phố đi bộ Nguyễn Huệ đến Bảo tàng Áo dài mất bao lâu? '},
        {'role': 'assistant', 'content': 'Bạn muốn đi bằng ô tô hay phương tiện khác? '},
    ]
    llm = MockLLMAdapter([finish('conversation')])
    chat(workflow(), 'ô tô', llm=llm, history=history,
         place_reader=object(), place_resolver=object())
    request = llm.requests[0]
    prompt = request.messages[0]['content']
    model_input = request.messages[-1]['content']
    assert 'previous places in their original order and call estimate_route' in prompt
    assert model_input['content'] == 'ô tô'
    assert model_input['history'] == history


@pytest.mark.parametrize('name', ['search_places', 'estimate_place_cost'])
def test_declarations_stop_immediately_and_keep_the_pending_turn(name):
    graph = workflow()
    previous = chat(graph, 'Lập lịch', planning_call()).run
    assert previous.pending_questions
    before = previous.model_dump(mode='json')
    graph.run_turn = AsyncMock()
    llm = MockLLMAdapter([dict(kind='tools', tool_calls=[dict(name=name, id='stub', arguments={})])])
    composer = MockLLMAdapter([])
    turn = chat(graph, 'Tra cứu', previous=previous, llm=llm, composer=composer)
    assert turn.error == turn.tool_status == 'TOOL_NOT_ALLOWED'
    assert name not in {spec['name'] for spec in llm.requests[0].tools}
    assert turn.run.model_dump(mode='json') == before
    graph.run_turn.assert_not_called()
    assert len(llm.requests) == 1 and not composer.requests


def test_verified_tool_output_can_be_read_again_and_composed_once():
    graph = workflow()
    graph.run_turn = AsyncMock(wraps=graph.run_turn)
    llm = MockLLMAdapter([planning_call(), planning_call(action='read_result', call_id='r'), finish()])
    composer = MockLLMAdapter([dict(kind='final', output=dict(text='Lịch trình đã sẵn sàng.'))])
    turn = chat(graph, 'Lập lịch', seed=TripRequest.model_validate(request('EXPLICIT')),
                llm=llm, composer=composer)
    assert turn.tool_status == 'COMPLETED' and turn.reply == 'Lịch trình đã sẵn sàng.'
    graph.run_turn.assert_awaited_once()
    assert len(llm.requests) == 3
    assert all(step.parallel_tool_calls is True for step in llm.requests)
    for step in llm.requests[1:]:
        result = step.messages[-1]['output']
        assert result['accepted_itinerary_id'] == str(turn.run.state.artifacts.itinerary_id)
        assert 'outputs' not in result and 'summary' in result['facts']
    assert len(composer.requests) == 1 and not composer.requests[0].tools
    days = {str(day.date) for day in turn.run.final_result.days}
    assert composer.requests[0].messages[-1]['content']['facts'] == {
        key: value for key, value in result['facts'].items() if key not in days}

    previous = GraphRun.model_validate_json(turn.run.model_dump_json())
    previous.outputs['validator'].is_valid = False
    rejected = chat(graph, 'Xem lại', planning_call(action='read_result'), previous=previous, composer=composer)
    assert rejected.error == 'UNVERIFIED_RESULT'
    assert len(composer.requests) == 1


def test_repeated_write_and_parallel_calls_never_run_twice():
    graph = workflow()
    graph.run_turn = AsyncMock(wraps=graph.run_turn)
    batch = planning_call()
    batch['tool_calls'].extend(planning_call(call_id='p2')['tool_calls'])
    assert chat(graph, 'Lập lịch', batch).error == 'MULTIPLE_TOOL_CALLS'
    graph.run_turn.assert_not_called()
    turn = chat(graph, 'Lập lịch', planning_call(), planning_call(call_id='p2'),
                seed=TripRequest.model_validate(request('EXPLICIT')))
    graph.run_turn.assert_awaited_once()
    assert turn.tool_status == 'COMPLETED'


@pytest.mark.parametrize('scope,noticed', [
    (['food', 'accommodation'], True), (['food', 'local_transport'], False), (None, False)])
@pytest.mark.parametrize('composed', [True, False])
def test_accepted_plan_reply_says_transport_is_not_priced(scope, noticed, composed):
    graph = workflow()
    previous = chat(graph, 'Lập lịch', planning_call(), seed=TripRequest.model_validate(request('EXPLICIT'))).run
    for itinerary in (previous.final_result, previous.outputs['planning_engine']):
        itinerary.budget_cost_categories = scope
    composer = MockLLMAdapter([dict(kind='final', output=dict(text='Lịch trình đã sẵn sàng.'))] if composed else [])
    turn = chat(graph, 'Xem lại', planning_call(action='read_result'), finish(), previous=previous, composer=composer)
    assert turn.tool_status == 'COMPLETED'
    text = 'Lịch trình đã sẵn sàng.' if composed else 'Lịch trình đã được kiểm tra và chấp nhận.'
    notice = '\n\nLưu ý: Chi phí trong lịch trình chưa bao gồm tiền di chuyển.' if noticed else ''
    assert turn.reply == text + notice


def test_schema_failure_and_timeout_do_not_commit_or_compose():
    graph = workflow()
    composer = MockLLMAdapter([])
    bad_patch = planning_call(change('meta.parser_status', 'ready'))
    invalid = chat(graph, 'abc', bad_patch, bad_patch, composer=composer)
    assert invalid.error == 'INVALID_ANSWER' and not invalid.run
    bad_arguments = planning_call(action='read_result', workflow_id='other')
    invalid = chat(graph, 'abc', bad_arguments, bad_arguments, composer=composer)
    assert invalid.error == 'INVALID_TOOL_ARGUMENTS'

    async def slow(*args, **kwargs):
        await asyncio.sleep(1)
    graph.run_turn = slow
    settings = AISettings(_env_file=None, plan_trip_timeout_seconds=0.01)
    timeout = chat(graph, 'abc', planning_call(), composer=composer, settings=settings)
    assert timeout.error == 'TOOL_TIMEOUT' and not timeout.run
    assert not composer.requests


def test_real_responses_adapter_emits_strict_tool_contract_and_stops_on_question():
    import json
    from ai.agents.llm.openai import OpenAILLMAdapter
    from test_openai_infrastructure import FakeClient, response

    arguments = dict(action='itinerary_planning', changes=[], bindings=[], destination_action='none',
                     selected_option_id=None, proposal_response=None, planning_response=None, keep=[], replace=[],
                     event_window_start=None, event_window_end=None)
    client = FakeClient([response([dict(type='function_call', id='fc_plan', call_id='plan',
        name='plan_trip', arguments=json.dumps(arguments), status='completed')])])
    llm = OpenAILLMAdapter(model='test-model', client=client)
    composer = MockLLMAdapter([])
    turn = chat(workflow(), 'Giúp tôi lên lịch', llm=llm, composer=composer)
    assert turn.tool_status == 'NEEDS_INPUT' and turn.reply == turn.run.pending_questions[0].question
    assert len(client.requests) == 1 and not composer.requests
    payload = client.requests[0]
    assert payload['parallel_tool_calls'] is True
    assert all(t['strict'] for t in payload['tools'])
    assert all('title' not in t['parameters'] for t in payload['tools'])
    plan = next(t for t in payload['tools'] if t['name'] == 'plan_trip')
    assert 'title' not in plan['parameters']['properties']['action']
    assert set(plan['parameters']['required']) == set(arguments)
    wire = payload['input'][-1]['content']
    assert 'Giúp tôi lên lịch' in wire
    context = json.loads(wire)
    assert context['content'] == 'Giúp tôi lên lịch'
    guide = context['trip_request_schema']
    assert set(guide) == set(TripRequest.model_fields) - {'meta', 'schema_version', 'missing_fields'}
    assert 'duration_days:integer' in guide['trip'] and 'selection_authority' not in guide['destination']
    assert 'day:integer' in guide['daily_preferences'] and 'is_hard:boolean' in guide['additional_constraints']
    assert 'service_tags?:[cafe]' in guide['preferences']
    assert '@Taxonomy' in guide['preferences'] and 'local_food' in context['value_types']['Taxonomy']
    assert 'service' in context['constraint_scopes']['place_feature']
    assert context['constraint_scopes']['avoid_region'] == ['destination']
    assert len(wire) < len(json.dumps(TripRequest.model_json_schema())) // 3


def test_model_choice_is_resolved_from_the_active_options_and_conflicts_are_rejected():
    from test_turn_processing import setup_turn
    from test_destination_resolution import result

    graph, _, components = setup_turn()
    components.destination_agent.select = AsyncMock(side_effect=[result(), result('selected')])
    first = chat(graph, 'Gợi ý', planning_call(action='destination_recommendation'),
                 seed=TripRequest.model_validate(request('USER_UNKNOWN'))).run
    assert first.pending_questions[0].kind == 'destination_choice'
    first_option, second_option = sorted(first.pending_questions[0].options, key=lambda o: o.rank)
    conflict = planning_call(change('destination.city', second_option.city),
                             action='destination_selection', selected_option_id=first_option.option_id)
    bad = chat(graph, 'A đi', conflict, conflict, previous=first)
    assert bad.error == 'INVALID_ANSWER' and bad.run == first
    assert 'chưa xử lý được' in bad.reply
    llm = MockLLMAdapter([planning_call(action='destination_selection', selected_option_id=first_option.option_id,
        bindings=[dict(item_no=1, paths=['destination.city'], evidence='A')])])
    composer = MockLLMAdapter([])
    selected = chat(graph, 'A đi', llm=llm, composer=composer, previous=first)
    assert selected.run.answers_history[-1].selected_option_id == first_option.option_id
    assert selected.tool_status == 'DESTINATION_RESOLVED'
    assert first_option.city in selected.reply and 'tìm hiểu thêm' in selected.reply
    assert not selected.run.pending_questions and not selected.run.itinerary_requested
    assert len(llm.requests) == 1 and not composer.requests


@pytest.mark.parametrize('bad_id, expected', [('unknown-id', 'active destination options'), (42, 'selected_option_id')])
def test_invalid_option_and_schema_can_be_retried_by_the_originating_agent(bad_id, expected):
    from test_turn_processing import setup_turn
    from test_destination_resolution import result

    graph, _, components = setup_turn()
    components.destination_agent.select = AsyncMock(side_effect=[result(), result('selected')])
    previous = chat(graph, 'Gợi ý', planning_call(action='destination_recommendation'),
                    seed=TripRequest.model_validate(request('USER_UNKNOWN'))).run
    option = min(previous.pending_questions[0].options, key=lambda item: item.rank)
    llm = MockLLMAdapter([planning_call(action='destination_selection', selected_option_id=bad_id),
        planning_call(action='destination_selection', selected_option_id=option.option_id, call_id='repair')])
    chosen = chat(graph, 'Mình chọn điểm đầu', llm=llm, previous=previous)
    assert chosen.tool_status == 'DESTINATION_RESOLVED'
    feedback = llm.requests[1].messages[-1]
    assert expected in (feedback['error']['message'] if feedback['error'] else
                        feedback['output']['validation_error'])
    assert llm.requests[1].messages[-2]['tool_calls'][0]['arguments']['selected_option_id'] == bad_id
    assert len(chosen.run.answers_history) == len(previous.answers_history) + 1


def test_invalid_finish_schema_can_be_retried_without_a_tool():
    llm = MockLLMAdapter([dict(kind='final', output=dict(kind='conversation', response_instruction=42)), finish('conversation')])
    turn = chat(workflow(), 'Chào bạn', llm=llm)
    assert not turn.error and not turn.run
    feedback = llm.requests[1].messages[-1]['content']
    assert feedback['validation_error'] == 'INVALID_AGENT_OUTPUT'
    assert feedback['issues'][0]['loc'] == ('response_instruction',)
    assert feedback['previous_output']['response_instruction'] == 42


def test_blank_conversation_reply_gets_one_retry_and_keeps_original_output():
    llm = MockLLMAdapter([dict(kind='final', output=dict(kind='conversation', response_instruction='', reply=' ')),
                         finish('conversation')])
    result = chat(workflow(), 'Chào bạn', llm=llm)
    assert result.reply == 'OK' and result.error is None
    assert len(llm.requests) == 2
    assert llm.requests[1].messages[-1]['content']['previous_output']['reply'] == ' '


def test_failure_notice_uses_latest_error_and_names_missing_input():
    from types import SimpleNamespace
    from ai.orchestration.response_router import _planning_notice
    from ai.schemas.trip_tools import PlanTripResult

    old = SimpleNamespace(message='[missing_required_fields] No authorized value/default for: preferences.pace')
    run = SimpleNamespace(errors=[old])
    notice = _planning_notice(run, PlanTripResult(status='AWAITING_RELAXATION'))
    assert 'Bạn muốn đi thư thả' in notice
    run.errors.append(SimpleNamespace(message='[place_embedding_not_configured] private provider error'))
    notice = _planning_notice(run, PlanTripResult(status='FAILED'))
    assert 'PLACE_EMBEDDING_API_KEY' in notice
    assert 'private provider error' not in notice and 'Bạn muốn đi thư thả' not in notice


def test_openai_invalid_json_is_resent_to_the_same_agent():
    from ai.agents.llm.openai import OpenAILLMAdapter
    from test_openai_infrastructure import FakeClient, response

    def final_message(body):
        return response([dict(type='message', id='msg_test', role='assistant', status='completed',
                              content=[dict(type='output_text', text=body, annotations=[])])])

    client = FakeClient([final_message('invalid JSON'),
                         final_message('{"kind":"conversation","response_instruction":"greeting","reply":"OK"}')])
    turn = chat(workflow(), 'Chào bạn', llm=OpenAILLMAdapter(model='test-model', client=client))
    assert not turn.error and len(client.requests) == 2
    feedback = client.requests[-1]['input'][-1]['content']
    assert 'INVALID_LLM_RESPONSE' in feedback and 'invalid JSON' in feedback


@pytest.mark.parametrize('invalid', [
    change('trip.timezone', 'Asia/Invalid'),
    change('additional_constraints', [dict(type='place_feature', scope='destination',
                                           description='Phòng đọc riêng', is_hard=True)]),
    change('preferences.taxonomy_interests', [dict(text='Unknown topic', taxonomy_ids=[], is_hard=True)]),
])
def test_invalid_typed_trip_change_is_retried_without_partial_commit(invalid):
    seed = TripRequest.model_validate(request('USER_UNKNOWN'))
    llm = MockLLMAdapter([
        planning_call(invalid, change('budget.amount', 1), action='destination_recommendation'),
        planning_call(call_id='retry', action='destination_recommendation'),
    ])
    turn = chat(workflow(), 'Gợi ý điểm đến', llm=llm, seed=seed)
    assert turn.tool_status == 'NEEDS_INPUT' and turn.request.budget.amount == seed.budget.amount
    assert len(llm.requests) == 2
    assert invalid['path'] in llm.requests[1].messages[-1]['output']['validation_error']
    assert turn.run.state.destination_round == 1
