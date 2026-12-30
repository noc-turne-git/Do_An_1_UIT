"""Real orchestration + scripted Agent A. No external services or edits to model output."""
import asyncio
from copy import deepcopy
from contextlib import contextmanager
from datetime import date, datetime, timezone
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from ai.agents.llm import MockLLMAdapter
from ai.config import AISettings
from ai.schemas.destination_showcase import DestinationShowcaseOutput, EventSource, ShowcasePlace
from ai.workflows.destination.event_sources import _cache, event_sources
from ai.workflows.destination.showcase import event_window, validate_advice
from ai.workflows.request_updates import empty_request
from test_catalog_destination import resolver, recommendation
from test_graph_workflow import workflow
from ai.workflows.planning.mock_workflow import mock_components
from orchestrator_support import chat, planning_call


def advice(areas=('da_lat', 'hoi_an')):
    return dict(introduction='Hai thành phố, hai trải nghiệm dành cho bạn.', destinations=[dict(
        area_id=area, headline=f'Khám phá {area}', description='Một chuyến đi nhiều điều thú vị.',
        why_it_fits='Hợp sở thích khám phá của bạn.',
        highlights=[dict(place_id=area + '-place', experience='Thưởng thức không gian và chụp ảnh.')],
        events=[], considerations='Giá trong catalog là tham khảo.') for area in areas],
        comparison=[dict(criterion='Trải nghiệm', values=[dict(area_id=a, text='Khám phá địa phương') for a in areas])],
        recommendation='Bạn có thể cân nhắc theo sở thích.', follow_up_question='Bạn thích trải nghiệm nào hơn?')


def places(areas=('da_lat', 'hoi_an')):
    return [ShowcasePlace(place_id=a + '-place', name='Địa điểm ' + a, area_id=a,
        photos=[{'url': 'data:image/jpeg;base64,AAAA'}]) for a in areas]


def scripted(*outputs):
    return MockLLMAdapter([dict(kind='final', output=o) for o in outputs])


def setup(monkeypatch, outputs=None):
    components = mock_components()
    components.destination_agent, _ = resolver(monkeypatch, [])
    graph = workflow(components)
    reader = SimpleNamespace(read_destination_candidates=AsyncMock(return_value=places()))
    events = AsyncMock(return_value=([], ['Nguồn sự kiện chưa có dữ liệu.']))
    llm = scripted(*(outputs or [advice()]))
    return graph, reader, events, llm


@pytest.mark.parametrize('disable_timeouts', [False, True])
def test_offer_uses_one_agent_a_for_all_cities_and_keeps_photos_out_of_model(monkeypatch, disable_timeouts):
    graph, reader, events, llm = setup(monkeypatch)
    composer = scripted()
    turn = chat(graph, 'Gợi ý hai nơi', recommendation('da_lat', 'hoi_an'),
        settings=AISettings(_env_file=None, disable_execution_timeouts=disable_timeouts),
        place_reader=reader, destination_events=events, destination_llm=llm, composer=composer)
    assert turn.error is None and turn.tool_status == 'NEEDS_INPUT'
    assert turn.destination_showcase.content == DestinationShowcaseOutput.model_validate(advice())
    assert turn.destination_showcase.question_id == str(turn.consultation.question.question_id)
    assert len(llm.requests) == 1 and not composer.requests
    assert reader.read_destination_candidates.await_count == 1 and events.await_count == 2
    assert 'data:image' not in json.dumps(llm.requests[0].messages)
    assert 'has_photo' in json.dumps(llm.requests[0].messages)
    assert turn.request.destination.city is None and turn.run is None
    assert 'Thưởng thức không gian' in turn.reply


def test_ranker_and_adviser_share_previous_user_needs_without_mutating_request(monkeypatch):
    graph, reader, events, llm = setup(monkeypatch)
    graph.components.destination_agent, ranker = resolver(monkeypatch, ['da_lat', 'hoi_an'])
    needs = 'Mình thích núi đồi, cần nơi yên tĩnh và ít đi bộ.'
    followup = 'So sánh hai điểm đến theo nhu cầu vừa nêu.'
    turn = chat(graph, followup, planning_call(action='destination_recommendation'),
        history=[dict(role='user', content=needs), dict(role='assistant', content='Assistant-only text')],
        place_reader=reader, destination_events=events, destination_llm=llm)
    assert turn.error is None and turn.destination_showcase
    assert ranker.run.call_args.args[1].input_data['traveler_messages'] == [needs, followup]
    data = json.dumps(llm.requests[0].messages, ensure_ascii=False)
    assert needs in data and followup in data and 'Assistant-only text' not in data
    assert not turn.request.preferences.interests and turn.run is None


def test_advice_uses_its_own_time_limit(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from ai.agents.contracts import AgentStatus
    from ai.agents.destination import showcase
    from ai.config import AISettings

    limits = []

    async def run(definition, *_args, **_kwargs):
        limits.append(definition.limits)
        return SimpleNamespace(status=AgentStatus.SUCCESS, output='advice')

    monkeypatch.setattr(showcase, 'create_agent_harness', lambda *_a, **_k: SimpleNamespace(run=run))
    context = SimpleNamespace(correlation_id='r', conversation_id='c')
    settings = AISettings(_env_file=None, llm_timeout_seconds=30, destination_advice_timeout_seconds=100)
    assert asyncio.run(showcase.advise(settings, context, {}, None, llm=object())) == 'advice'
    assert (limits[0].llm_timeout, limits[0].timeout) == (100, 202)


def test_choice_keeps_the_original_consultation_and_does_not_regenerate(monkeypatch):
    graph, reader, events, llm = setup(monkeypatch)
    first = chat(graph, 'Đi đâu?', recommendation('da_lat', 'hoi_an'),
        place_reader=reader, destination_events=events, destination_llm=llm)
    second = chat(graph, 'Đà Lạt', llm=scripted(), seed=first.request, consultation=first.consultation,
        destination_option_id='da_lat', episode_id=first.consultation.episode_id,
        question_id=first.consultation.question.question_id,
        place_reader=reader, destination_events=events, destination_llm=llm)
    assert second.tool_status == 'DESTINATION_RESOLVED' and second.destination_showcase is None
    assert second.request.destination.city == 'Đà Lạt' and second.run is None
    assert len(llm.requests) == 1


def test_invalid_id_repairs_once_and_never_silently_substitutes(monkeypatch):
    invalid = advice()
    invalid['destinations'][0]['highlights'][0]['place_id'] = 'made-up'
    original = deepcopy(invalid)
    graph, reader, events, llm = setup(monkeypatch, [invalid, advice()])
    turn = chat(graph, 'Đi đâu?', recommendation('da_lat', 'hoi_an'),
        place_reader=reader, destination_events=events, destination_llm=llm)
    assert not turn.error and len(llm.requests) == 2
    assert invalid == original
    feedback = json.dumps(llm.requests[1].messages, ensure_ascii=False)
    assert 'made-up' in feedback and 'Invalid or duplicate place_id' in feedback


def test_exhausted_repair_retains_saved_request_and_question(monkeypatch):
    graph, reader, events, llm = setup(monkeypatch)
    first = chat(graph, 'Đi đâu?', recommendation('da_lat', 'hoi_an'),
        place_reader=reader, destination_events=events, destination_llm=llm)
    previous = first.consultation.model_dump(mode='json')
    invalid = advice()
    invalid['destinations'][0]['highlights'][0]['place_id'] = 'made-up'
    failed = chat(graph, 'Thêm sở thích', recommendation('da_lat', 'hoi_an', action='refine'),
        seed=first.request, consultation=first.consultation, place_reader=reader,
        destination_events=events, destination_llm=scripted(invalid, invalid))
    assert failed.error == 'DESTINATION_ADVICE_FAILED' and failed.destination_showcase is None
    assert failed.request == first.request
    assert failed.consultation.model_dump(mode='json') == previous


def test_execution_error_rolls_back_the_tool_transaction_before_publishing():
    from ai.orchestration.context import TurnContext
    from ai.schemas.trip_tools import PlanTripArgs
    from ai.tools.itinerary.plan_trip import PlanTripTool
    from ai.workflows.turns import TurnResult

    context = TurnContext(content='Gợi ý thêm', history=[], correlation_id='test',
                          conversation_id='chat', current_date=date(2026, 11, 4))
    staged = []
    @contextmanager
    def atomic():
        try:
            yield
        except Exception:
            staged.clear()
            raise
    async def update(*args, **kwargs):
        staged.append('new-question')
        request = empty_request()
        request.trip.duration_days = 3
        return TurnResult(request, planning=False)
    service = SimpleNamespace(graph=SimpleNamespace(persistence=SimpleNamespace(tool_transaction=atomic)),
                              update=update)
    tool = PlanTripTool(service, context,
        showcase=SimpleNamespace(enrich=AsyncMock(side_effect=RuntimeError('rendering failure'))))
    result = asyncio.run(tool.execute(PlanTripArgs(action='destination_recommendation', changes=[])))
    assert result.status == 'FAILED' and staged == []
    assert tool.turn.request == context.request and tool.turn.destination_showcase is None


def source():
    return EventSource(source_id='source', area_id='da_lat', title='Lịch chính thức', url='https://example.org/event',
        excerpt='Lễ hội hoa tại Đà Lạt từ 05/11/2026 đến 07/11/2026.', retrieved_at=datetime.now(timezone.utc))


def with_event():
    raw = advice()
    raw['destinations'][0]['events'] = [dict(source_id='source', name='Lễ hội hoa',
        start_date='2026-11-05', end_date='2026-11-07', location='Đà Lạt', experience='Khám phá hoa.',
        evidence=source().excerpt, image_index=None)]
    return raw


@pytest.mark.parametrize('mutation', ['wrong_area', 'stale_year', 'fake_quote', 'wrong_image', 'reordered'])
def test_source_and_date_field_conflicts_are_rejected(mutation):
    raw = with_event()
    event = raw['destinations'][0]['events'][0]
    if mutation == 'wrong_area':
        raw['destinations'][1]['events'] = raw['destinations'][0]['events']
    elif mutation == 'stale_year':
        event.update(start_date='2025-11-05', end_date='2025-11-07')
    elif mutation == 'fake_quote':
        event['evidence'] = 'invented source quotation'
    elif mutation == 'wrong_image':
        event['image_index'] = 0
    else:
        raw['destinations'].reverse()
    with pytest.raises(ValueError):
        validate_advice(DestinationShowcaseOutput.model_validate(raw),
            [SimpleNamespace(option_id=a) for a in ('da_lat', 'hoi_an')], places(), [source()],
            date(2026, 11, 4), date(2026, 12, 3), date(2026, 11, 4))


def test_reference_window_does_not_write_trip_dates():
    request = empty_request()
    before = request.model_dump()
    assert event_window(request, date(2026, 11, 4)) == (date(2026, 11, 4), date(2026, 12, 3), 'reference')
    assert request.model_dump() == before
    request.trip.start_date = date(2027, 1, 1)
    request.trip.duration_days = 3
    assert event_window(request, date(2026, 11, 4)) == (date(2027, 1, 1), date(2027, 1, 3), 'trip')


def test_explicit_event_month_is_read_only_and_shared_by_both_destination_tools():
    from ai.schemas.trip_tools import PlanTripArgs, RecommendDestinationArgs
    request = empty_request()
    before = request.model_dump()
    for model, fields in ((RecommendDestinationArgs, dict(ranked_areas=[], destination_action='none')),
                          (PlanTripArgs, dict(action='destination_recommendation'))):
        args = model(changes=[], event_window_start='2027-02-01', event_window_end='2027-02-28', **fields)
        assert event_window(request, date(2026, 11, 4), args) == (date(2027, 2, 1), date(2027, 2, 28), 'requested')
        with pytest.raises(ValueError):
            model(changes=[], event_window_start='2027-02-01', **fields)
        with pytest.raises(ValueError):
            model(changes=[], event_window_start='2027-02-28', event_window_end='2027-02-01', **fields)
    assert request.model_dump() == before


def test_tavily_source_images_and_cache_are_scoped_to_the_source():
    _cache.clear()
    calls = []
    def handler(request):
        payload = json.loads(request.content)
        calls.append(payload)
        assert payload['search_depth'] == 'basic' and payload['include_answer'] is False
        assert payload['include_images'] and not payload['auto_parameters']
        return httpx.Response(200, json={'images': ['https://example.org/unrelated.jpg'], 'results': [
            {'url': 'https://example.org/event', 'title': 'Lịch sự kiện', 'content': source().excerpt,
             'images': [{'url': 'https://example.org/poster.jpg', 'description': 'Poster sự kiện'}]},
            {'url': 'javascript:alert(1)', 'content': 'malformed'}]})
    async def run():
        settings = AISettings(_env_file=None, tavily_api_key='test')
        kwargs = dict(transport=httpx.MockTransport(handler))
        first = await event_sources(settings, 'da_lat', 'Đà Lạt', date(2026, 11, 4), date(2026, 12, 3), **kwargs)
        second = await event_sources(settings, 'da_lat', 'Đà Lạt', date(2026, 11, 4), date(2026, 12, 3), **kwargs)
        assert first == second and len(first[0]) == 1
        assert [i['url'] for i in first[0][0].images] == ['https://example.org/poster.jpg']
        assert len(calls) == 1
    asyncio.run(run())
    _cache.clear()


@pytest.mark.parametrize('status', [402, 429, 500])
def test_event_provider_failure_returns_no_fabricated_events(status):
    _cache.clear()
    async def run():
        result, warnings = await event_sources(AISettings(_env_file=None, tavily_api_key='test'),
            'da_lat', 'Đà Lạt', date(2026, 11, 4), date(2026, 12, 3),
            transport=httpx.MockTransport(lambda request: httpx.Response(status)))
        assert result == [] and warnings
    asyncio.run(run())
