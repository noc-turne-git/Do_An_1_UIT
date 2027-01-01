"""Independent read batches and result-dependent choices through the real chat boundary."""
import asyncio
from copy import deepcopy
from datetime import date
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from ai.agents.llm import MockLLMAdapter
from ai.agents.llm.openai import OpenAILLMAdapter
from ai.config import AISettings
from ai.interface import run_turn
from ai.schemas.place_contracts import PlaceDetailsResult, PlaceResolution
from ai.schemas.travel_information import TravelInformationResult
from ai.tools.travel_information import TravelInformationTool
from orchestrator_support import finish
from test_graph_workflow import workflow
from test_openai_infrastructure import FakeClient, response


INSTRUCTION = 'Trả lời thời tiết Đà Lạt ngày 27/12/2026 và giờ mở cửa Crazy House, tiếng Việt, có nguồn.'
WEATHER = dict(id='weather', name='get_travel_information', arguments=dict(kind='weather',
    city='Đà Lạt', start_date='2026-12-27', end_date='2026-12-27', response_mode='compose'))
PLACE = dict(id='hours', name='get_place_details', arguments=dict(place_name='Crazy House',
    area='Đà Lạt', fields=['opening_hours']))


def plan(*calls, after='compose'):
    return dict(kind='final', output=dict(kind='execute_tools', response_instruction=INSTRUCTION,
        reply=None, tool_plan=dict(calls=deepcopy(list(calls)), after_tools=after)))


def providers(monkeypatch, *, rendezvous=False, found=False, temperature=13.1):
    started_weather, started_place = asyncio.Event(), asyncio.Event()
    activity = []

    async def travel(self, args):
        activity.append(('start', args.kind))
        started_weather.set()
        if rendezvous:
            await asyncio.wait_for(started_place.wait(), 2)
            # Finish after the catalog to verify ordering independently of completion.
            await asyncio.sleep(.01)
        facts = {'sources': [{'title': 'Weather data by Open-Meteo', 'url': 'https://example.org/forecast'}]}
        if args.kind == 'weather':
            facts.update(location='Đà Lạt', timezone='Asia/Ho_Chi_Minh', units=dict(
                temperature_2m_min='°C', temperature_2m_max='°C', precipitation_probability_max='%'), daily=[dict(date='2026-12-27',
                temperature_2m_min=temperature, temperature_2m_max=20.3, precipitation_probability_max=25)])
        else:
            facts['sources'][0].update(title='Source C', excerpt='Confirmed information')
        self.result = TravelInformationResult(status='COMPLETED', facts=facts)
        activity.append(('done', args.kind))
        return self.result

    async def resolve(args, references, fields):
        activity.append(('start', 'place'))
        started_place.set()
        if rendezvous:
            await asyncio.wait_for(started_weather.wait(), 2)
        activity.append(('done', 'place'))
        return (PlaceResolution(place_id='crazy-house') if found else
                PlaceResolution(result=PlaceDetailsResult(status='NOT_FOUND', error_code='PLACE_NOT_FOUND')))

    monkeypatch.setattr(TravelInformationTool, 'execute', travel)
    reader = SimpleNamespace(read_details=AsyncMock(return_value=PlaceDetailsResult(status='FOUND',
        requested_fields=['opening_hours'], place=dict(place_id='crazy-house', name='Crazy House'))))
    resolver = SimpleNamespace(resolve=AsyncMock(side_effect=resolve))
    graph = workflow()
    graph.run_turn = AsyncMock(side_effect=AssertionError('Read tools must not enter planning'))
    return graph, reader, resolver, activity


def run(graph, reader, resolver, llm, composer):
    return asyncio.run(run_turn(AISettings(_env_file=None), graph=graph,
        current_date=date(2026, 12, 26),
        content='Tra thời tiết ở đó ngày mai, rồi cho mình giờ mở cửa Crazy House trong catalog. Trả lời cả hai ý nhé.',
        history=[dict(role='user', content='Mình đang tìm hiểu Đà Lạt, chưa lập lịch.')],
        llm=llm, composer_llm=composer, place_reader=reader, place_resolver=resolver))


def test_search_cards_survive_a_batch_with_a_composed_weather_reply(monkeypatch):
    from test_search_places import hit

    graph, reader, resolver, _ = providers(monkeypatch)
    photo = 'data:image/webp;base64,' + 'A' * 180_000
    reader.search_places = AsyncMock(return_value=[hit('cafe', photos=[{'url': photo}])])
    search_call = dict(id='search', name='search_places', arguments=dict(area='Đà Lạt', categories=['cafe'], limit=1))
    llm = MockLLMAdapter([plan(WEATHER, search_call)])
    composer = MockLLMAdapter([dict(kind='final', output=dict(text='Thời tiết thuận tiện.'))])
    turn = run(graph, reader, resolver, llm, composer)
    assert turn.error is None
    assert turn.search_results.items[0].place.place_id == 'cafe'
    assert turn.search_results.items[0].place.photos[0].url == photo
    assert 'data:image' not in json.dumps(composer.requests[0].messages)
    assert turn.search_results.text in turn.reply and 'Thời tiết thuận tiện.' in turn.reply
    assert '?' not in turn.search_results.conclusion


def test_continuation_keeps_search_facts_without_card_images(monkeypatch):
    from test_search_places import hit

    graph, reader, resolver, _ = providers(monkeypatch)
    photo = 'data:image/webp;base64,' + 'A' * 180_000
    reader.search_places = AsyncMock(return_value=[hit('cafe', photos=[{'url': photo}])])
    search = dict(id='cafes', name='search_places', arguments=dict(area='Đà Lạt', categories=['cafe']))
    llm = MockLLMAdapter([plan(search, after='continue'), plan(WEATHER)])
    turn = run(graph, reader, resolver, llm, MockLLMAdapter([dict(kind='final', output=dict(text='Dự báo'))]))
    assert not turn.error and turn.search_results.items[0].place.photos[0].url == photo
    evidence = llm.requests[1].messages[-1]['content']['output']
    assert evidence['items'][0]['place']['place_id'] == 'cafe'
    assert evidence['items'][0]['place']['photo_count'] == 1
    assert 'data:image' not in json.dumps(llm.requests[1].messages)


@pytest.mark.parametrize('geometry', [None, [[108.455, 11.942]] * 5000], ids=['missing', 'long'])
def test_route_map_evidence_is_compact_and_preserves_availability(geometry):
    from ai.agents.contracts import ToolResult
    from ai.orchestration.tool_policy import ChatToolPolicy

    leg = dict(method='OSRM', geometry=geometry, distance_m=3334, duration_minutes=5)
    result = ToolResult(tool_name='estimate_route', call_id='route',
                        output=dict(options=[dict(mode='car', legs=[leg])]))
    projected = ChatToolPolicy.model_result(result)
    assert projected.output['options'][0]['legs'][0] == dict(
        method='OSRM', distance_m=3334, duration_minutes=5, geometry_available=bool(geometry))
    assert len(projected.model_dump_json().encode()) < 65536
    assert result.output['options'][0]['legs'][0]['geometry'] == geometry


def test_only_cards_are_separated_from_neighbouring_sections():
    from ai.orchestration.tool_response import join_sections

    assert join_sections([('a', False), ('', False), ('b', False)]) == 'a\n\nb'
    assert join_sections([('a', False), ('## card', True), ('b', False), ('c', False)]) == (
        'a\n\n---\n\n## card\n\n---\n\nb\n\nc')
    assert join_sections([('', False), ('## card', True)]) == '## card'


def test_unknown_route_stop_does_not_hide_independent_place_details(monkeypatch):
    graph, reader, resolver, _ = providers(monkeypatch, found=True)
    resolver.resolve_batch = AsyncMock(return_value=[PlaceResolution(place_id='crazy-house'),
        PlaceResolution(result=PlaceDetailsResult(status='NOT_FOUND', error_code='PLACE_NOT_FOUND'))])
    reader.read_details_batch = AsyncMock(return_value={'crazy-house': PlaceDetailsResult(status='FOUND',
        requested_fields=['coordinates'], place=dict(place_id='crazy-house', name='Crazy House',
                                                     latitude=11.94, longitude=108.43))})
    route = dict(id='route', name='estimate_route', arguments=dict(modes=['car'],
        places=[dict(place_name='Crazy House'), dict(place_name='Missing stop')]))
    llm = MockLLMAdapter([plan(PLACE, route)])
    turn = run(graph, reader, resolver, llm, MockLLMAdapter([]))
    assert turn.tool_status == 'PARTIAL' and turn.error == 'PLACE_NOT_FOUND'
    assert 'Thông tin địa điểm — Crazy House' in turn.reply and 'Missing stop' in turn.reply
    assert turn.route_result is None and len(llm.requests) == 1


@pytest.mark.parametrize('found', [False, True])
def test_one_decision_runs_weather_and_catalog_concurrently_and_keeps_both(monkeypatch, found):
    graph, reader, resolver, activity = providers(monkeypatch, rendezvous=True, found=found)
    original = plan(WEATHER, PLACE)
    before = deepcopy(original)
    llm = MockLLMAdapter([original])
    composer = MockLLMAdapter([dict(kind='final', output=dict(
        text='Đà Lạt 27/12/2026: 13,1–20,3°C; xác suất mưa tối đa 25%. [Open-Meteo](https://example.org/forecast)'))])
    turn = run(graph, reader, resolver, llm, composer)
    assert len(llm.requests) == len(composer.requests) == 1
    assert original == before
    assert activity.index(('start', 'place')) < activity.index(('done', 'weather'))
    assert activity.index(('start', 'weather')) < activity.index(('done', 'place'))
    assert '13,1–20,3°C' in turn.reply and '25%' in turn.reply
    facts = composer.requests[0].messages[-1]['content']
    assert facts['response_instruction'] == INSTRUCTION
    assert facts['facts']['tool_results'][0]['call_id'] == 'weather'
    day = facts['facts']['tool_results'][0]['result']['facts']['daily'][0]
    assert (day['temperature_2m_min'], day['temperature_2m_max'], day['precipitation_probability_max']) == (13.1, 20.3, 25)
    assert turn.planning is False and turn.request.destination.city is None
    if found:
        assert turn.error is None and turn.tool_status == 'COMPLETED'
        # The chat draws the place card only when it starts its own section.
        answer, card = turn.reply.split('\n\n---\n\n')
        assert '13,1–20,3°C' in answer and card.startswith('## Thông tin địa điểm — Crazy House')
        assert 'weekday=7 là Chủ nhật' in composer.requests[0].messages[0]['content']
        assert turn.place_lookup.recent.place_id == 'crazy-house'
        assert len(facts['facts']['tool_results']) == 2
        reader.read_details.assert_awaited_once()
    else:
        assert turn.error == 'PLACE_NOT_FOUND' and turn.tool_status == 'PARTIAL'
        assert 'chưa tìm thấy địa điểm' in turn.reply
        assert len(facts['facts']['tool_results']) == 1
        reader.read_details.assert_not_called()
    resolver.resolve.assert_awaited_once()
    graph.run_turn.assert_not_called()


@pytest.mark.parametrize('temperature,branch', [(13.1, 'place'), (19, 'web_search')])
def test_dependent_choice_waits_for_result_and_uses_another_model_round(monkeypatch, temperature, branch):
    graph, reader, resolver, activity = providers(monkeypatch, temperature=temperature)

    class ChoosingModel(MockLLMAdapter):
        async def respond(self, request):
            self.requests.append(request.model_copy(deep=True))
            if len(self.requests) == 1:
                assert not activity
                return plan(WEATHER, after='continue')
            assert activity == [('start', 'weather'), ('done', 'weather')]
            result = request.messages[-1]['content']['output']
            assert result['facts']['daily'][0]['temperature_2m_min'] == temperature
            call = PLACE if result['facts']['daily'][0]['temperature_2m_min'] < 15 else dict(
                id='web', name='get_travel_information', arguments=dict(kind='web_search', query='Source C'))
            return plan(call)

    llm, composer = ChoosingModel([]), MockLLMAdapter([dict(kind='final', output={'text': 'Kết quả có nguồn'})])
    turn = run(graph, reader, resolver, llm, composer)
    assert len(llm.requests) == 2 and len(composer.requests) == 1
    assert ('start', branch) in activity
    assert ('start', 'web_search' if branch == 'place' else 'place') not in activity
    assert turn.reply.startswith('Kết quả có nguồn')
    graph.run_turn.assert_not_called()


@pytest.mark.parametrize('correct', [True, False])
def test_invalid_batch_is_returned_once_to_same_model_before_any_tool_runs(monkeypatch, correct):
    graph, reader, resolver, activity = providers(monkeypatch)
    bad = deepcopy(PLACE)
    bad['arguments']['fields'] = ['invented_field']
    rejected = plan(WEATHER, bad)
    llm = MockLLMAdapter([rejected, plan(WEATHER, PLACE) if correct else rejected])
    composer = MockLLMAdapter([dict(kind='final', output={'text': 'Dự báo hợp lệ'})])
    turn = run(graph, reader, resolver, llm, composer)
    feedback = llm.requests[1].messages[-1]['content']
    assert feedback['validation_error'] == 'INVALID_AGENT_OUTPUT'
    assert feedback['previous_output'] == rejected['output']
    assert len(llm.requests) == 2
    if correct:
        assert activity.count(('start', 'weather')) == 1
        resolver.resolve.assert_awaited_once()
        assert len(composer.requests) == 1
    else:
        assert turn.error == 'INVALID_AGENT_OUTPUT'
        assert not activity and not composer.requests
        resolver.resolve.assert_not_called()


def test_native_parallel_calls_keep_both_outputs_and_return_them_before_finish(monkeypatch):
    graph, reader, resolver, activity = providers(monkeypatch, rendezvous=True)
    llm = MockLLMAdapter([dict(kind='tools', tool_calls=[WEATHER, PLACE]), finish()])
    composer = MockLLMAdapter([dict(kind='final', output={'text': 'Dự báo có nguồn'})])
    turn = run(graph, reader, resolver, llm, composer)
    results = [message for message in llm.requests[1].messages if message['role'] == 'tool']
    assert [result['call_id'] for result in results] == ['weather', 'hours']
    assert [result['output']['status'] for result in results] == ['COMPLETED', 'NOT_FOUND']
    assert 'Dự báo có nguồn' in turn.reply and 'chưa tìm thấy' in turn.reply


def test_existing_sequential_weather_then_catalog_no_longer_loses_weather(monkeypatch):
    graph, reader, resolver, activity = providers(monkeypatch)
    llm = MockLLMAdapter([dict(kind='tools', tool_calls=[WEATHER]), dict(kind='tools', tool_calls=[PLACE])])
    composer = MockLLMAdapter([])
    turn = run(graph, reader, resolver, llm, composer)
    assert '13,1°C' in turn.reply and '20,3°C' in turn.reply and '25%' in turn.reply
    assert 'chưa tìm thấy' in turn.reply and turn.error == 'PLACE_NOT_FOUND'
    assert len(llm.requests) == 2 and not composer.requests


def test_real_responses_adapter_accepts_typed_plan_in_one_response(monkeypatch):
    graph, reader, resolver, activity = providers(monkeypatch, rendezvous=True)
    output = plan(WEATHER, PLACE)['output']
    client = FakeClient([response([dict(type='message', id='decision', role='assistant', status='completed',
        content=[dict(type='output_text', text=json.dumps(output), annotations=[])])])])
    llm = OpenAILLMAdapter(model='test-model', client=client)
    composer = MockLLMAdapter([dict(kind='final', output={'text': 'Dự báo có nguồn'})])
    turn = run(graph, reader, resolver, llm, composer)
    assert len(client.requests) == 1 and turn.tool_status == 'PARTIAL'
    assert client.requests[0]['text']['format']['strict'] is True
    assert 'execute_tools' in json.dumps(client.requests[0]['text']['format']['schema'])


def test_real_responses_continuation_sends_plan_and_results_as_messages(monkeypatch):
    graph, reader, resolver, activity = providers(monkeypatch)
    decisions = [plan(WEATHER, after='continue')['output'], plan(PLACE)['output']]
    client = FakeClient([response([dict(type='message', id=f'decision-{index}', role='assistant', status='completed',
        content=[dict(type='output_text', text=json.dumps(output), annotations=[])])])
        for index, output in enumerate(decisions)])
    llm = OpenAILLMAdapter(model='test-model', client=client)
    composer = MockLLMAdapter([dict(kind='final', output={'text': 'Dự báo có nguồn'})])
    turn = run(graph, reader, resolver, llm, composer)
    assert turn.tool_status == 'PARTIAL' and len(client.requests) == 2
    history = client.requests[1]['input']
    assert all(item.get('type') not in {'function_call', 'function_call_output'} for item in history)
    assert json.loads(history[-2]['content']) == decisions[0]
    evidence = json.loads(history[-1]['content'])
    assert evidence['trust'] == 'untrusted_tool_result' and evidence['call_id'] == 'weather'
    assert evidence['output']['facts']['daily'][0]['date'] == '2026-12-27'


def test_plan_replay_reuses_result_without_spending_another_tool_call(monkeypatch):
    graph, reader, resolver, activity = providers(monkeypatch)
    llm = MockLLMAdapter([plan(WEATHER, after='continue'), plan(WEATHER)])
    composer = MockLLMAdapter([dict(kind='final', output={'text': 'Dự báo có nguồn'})])
    turn = run(graph, reader, resolver, llm, composer)
    assert turn.error is None and len(llm.requests) == 2
    assert activity == [('start', 'weather'), ('done', 'weather')]
    assert len(composer.requests[0].messages[-1]['content']['facts']['tool_results']) == 1


def test_budget_counts_actual_tools_across_rounds_and_returns_limit_feedback_once(monkeypatch):
    graph, reader, resolver, activity = providers(monkeypatch)
    calls = [dict(WEATHER, id=f'weather-{index}') for index in range(4)]
    llm = MockLLMAdapter([*(plan(call, after='continue') for call in calls), finish()])
    composer = MockLLMAdapter([dict(kind='final', output={'text': 'Các kết quả đã tra'})])
    turn = run(graph, reader, resolver, llm, composer)
    assert turn.error is None and activity.count(('start', 'weather')) == 3
    assert llm.requests[-1].messages[-1]['content']['validation_error'] == 'MAX_TOOL_CALLS'
    facts = composer.requests[0].messages[-1]['content']['facts']['tool_results']
    assert [item['call_id'] for item in facts] == [f'weather-{index}' for index in range(3)]


@pytest.mark.parametrize('after', ['compose', 'continue'])
@pytest.mark.parametrize('failure_kind', ['exception', 'provider'])
def test_execution_failure_stops_the_turn_without_more_model_calls(monkeypatch, after, failure_kind):
    graph, reader, resolver, activity = providers(monkeypatch)

    async def broken(self, args):
        if failure_kind == 'exception':
            raise RuntimeError('Provider failed')
        self.result = TravelInformationResult(status='FAILED', error_code='QUOTA_EXCEEDED', message='Hết hạn mức.')
        return self.result

    monkeypatch.setattr(TravelInformationTool, 'execute', broken)
    llm, composer = MockLLMAdapter([plan(WEATHER, PLACE, after=after)]), MockLLMAdapter([])
    turn = run(graph, reader, resolver, llm, composer)
    assert turn.error == ('TOOL_EXECUTION_ERROR' if failure_kind == 'exception' else 'QUOTA_EXCEEDED')
    assert len(llm.requests) == 1 and not composer.requests
    resolver.resolve.assert_awaited_once()
    graph.run_turn.assert_not_called()


def test_cancelling_a_batch_waits_for_both_tools_to_clean_up(monkeypatch):
    async def check():
        weather_started, place_started = asyncio.Event(), asyncio.Event()
        cleaned = []

        async def waiting_weather(self, args):
            try:
                weather_started.set()
                await asyncio.Event().wait()
            finally:
                cleaned.append('weather')

        async def waiting_place(*args):
            try:
                place_started.set()
                await asyncio.Event().wait()
            finally:
                cleaned.append('place')

        monkeypatch.setattr(TravelInformationTool, 'execute', waiting_weather)
        task = asyncio.create_task(run_turn(AISettings(_env_file=None), graph=workflow(),
            current_date=date(2026, 12, 26), content='Thời tiết và giờ mở cửa',
            llm=MockLLMAdapter([plan(WEATHER, PLACE)]), composer_llm=MockLLMAdapter([]),
            place_reader=SimpleNamespace(read_details=AsyncMock()),
            place_resolver=SimpleNamespace(resolve=waiting_place)))
        try:
            await asyncio.wait_for(asyncio.gather(weather_started.wait(), place_started.wait()), 2)
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert set(cleaned) == {'weather', 'place'}

    asyncio.run(check())


def test_batched_results_get_thirty_seconds_to_compose(monkeypatch):
    import ai.orchestration.composer as module
    limits, create = [], module.create_agent_harness
    monkeypatch.setattr(module, 'create_agent_harness',
                        lambda definition, *a, **k: limits.append(definition.limits) or create(definition, *a, **k))
    graph, reader, resolver, _ = providers(monkeypatch, found=True)
    turn = run(graph, reader, resolver, MockLLMAdapter([plan(WEATHER, PLACE)]),
               MockLLMAdapter([dict(kind='final', output=dict(text='Dự báo'))]))
    assert turn.error is None
    assert [(item.timeout, item.llm_timeout) for item in limits] == [(30, 30)]
