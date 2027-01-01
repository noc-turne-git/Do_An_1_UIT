"""Provider failures and chat boundaries without network or paid requests."""
import asyncio
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from ai.agents.destination.catalog import AREA_CITIES, AREA_COORDINATES, area_key
from ai.config import AISettings
from ai.agents.llm import MockLLMAdapter
from ai.schemas.travel_information import TravelInformationArgs
from ai.schemas.place_contracts import PlaceDetailsResult
from ai.tools.travel_information import TravelInformationTool, FORECAST, GEOCODE, SEARCH
from orchestrator_support import chat, finish
from test_graph_workflow import workflow


def weather(**kwargs):
    return TravelInformationArgs(kind='weather', city='Đà Lạt',
        start_date=date(2026, 11, 4), end_date=date(2026, 11, 4), **kwargs)


def elsewhere(city='Buôn Ma Thuột', **kwargs):
    """A city outside the catalog, which still needs geocoding."""
    return weather(**kwargs).model_copy(update={'city': city})


def tool(handler, **kwargs):
    return TravelInformationTool(SimpleNamespace(current_date=date(2026, 11, 4)),
        AISettings(_env_file=None, **kwargs), transport=httpx.MockTransport(handler))


def forecast(request):
    if str(request.url).startswith(GEOCODE):
        return httpx.Response(200, json={'results': [dict(name='Buôn Ma Thuột', country_code='VN', latitude=12.67, longitude=108.04)]})
    assert str(request.url).startswith(FORECAST)
    return httpx.Response(200, json={'timezone': 'Asia/Ho_Chi_Minh', 'daily_units': {
        'temperature_2m_max': '°C', 'temperature_2m_min': '°C', 'precipitation_probability_max': '%'},
        'daily': dict(time=['2026-11-04'], temperature_2m_max=[24], temperature_2m_min=[16],
                      weather_code=[3], precipitation_probability_max=[60])})


def test_weather_sources_and_exact_dates():
    result = asyncio.run(tool(forecast).execute(weather()))
    assert result.status == 'COMPLETED'
    assert result.facts['daily'][0]['temperature_2m_max'] == 24
    assert [source['title'] for source in result.facts['sources']] == ['GeoNames', 'Weather data by Open-Meteo']
    assert 'start_date=2026-11-04' in result.facts['sources'][-1]['url']


@pytest.mark.parametrize('letter', ['\u0110', '\u0111', '\u00d0', '\u00f0'])
def test_area_key_folds_every_d_variant(letter):
    assert area_key(f'{letter}à Lạt') == 'da_lat'
    assert area_key(f'Thành phố {letter}à Nẵng') == 'da_nang'
    assert area_key(f'Lâm {letter}ồng') == 'lam_dong'


def eth_forecast(request):
    if str(request.url).startswith(GEOCODE):
        return httpx.Response(200, json={'results': [
            dict(name='\u00d0ồng Hới', country_code='VN', latitude=17.47, longitude=106.62)]})
    return forecast(request)


def test_chat_weather_accepts_eth_spelling_from_geocoder(monkeypatch):
    import ai.orchestration.llm_orchestrator as module
    monkeypatch.setattr(module, 'TravelInformationTool', lambda context, settings, *a:
        TravelInformationTool(context, settings, transport=httpx.MockTransport(eth_forecast)))
    call = dict(kind='tools', tool_calls=[dict(id='weather', name='get_travel_information',
                arguments=elsewhere('Đồng Hới', response_mode='brief_weather').model_dump(mode='json'))])
    turn = chat(workflow(), 'Thời tiết Đồng Hới hôm nay?', call, composer=MockLLMAdapter([]))
    assert turn.error is None and turn.tool_status == 'COMPLETED'
    assert '**Cao nhất:** 24°C' in turn.reply


def test_geocoding_and_forecast_durations_are_logged_separately(caplog):
    caplog.set_level('INFO', logger='ai.tools.travel_information')
    steps = lambda: [record.args[:2] for record in caplog.records if record.name == 'ai.tools.travel_information']
    asyncio.run(tool(forecast).execute(elsewhere()))
    assert steps() == [('geocoding', 'completed'), ('forecast', 'completed')]

    caplog.clear()
    async def slow_forecast(request):
        if str(request.url).startswith(FORECAST):
            await asyncio.sleep(5)
        return forecast(request)
    result = asyncio.run(tool(slow_forecast, travel_information_timeout_seconds=.2).execute(elsewhere()))
    assert result.error_code == 'TRAVEL_INFORMATION_TIMEOUT'
    assert steps() == [('geocoding', 'completed'), ('forecast', 'failed')]
    assert AISettings.model_fields['travel_information_timeout_seconds'].default == 12


@pytest.mark.parametrize('status,code', [(429, 'QUOTA_EXCEEDED'), (432, 'QUOTA_EXCEEDED'), (503, 'PROVIDER_UNAVAILABLE')])
def test_provider_errors(status, code):
    result = asyncio.run(tool(lambda request: httpx.Response(status)).execute(weather()))
    assert result.error_code == code and not result.facts


def test_timeout_and_no_data():
    def timeout(request):
        raise httpx.ReadTimeout('timeout', request=request)
    assert asyncio.run(tool(timeout).execute(weather())).error_code == 'TRAVEL_INFORMATION_TIMEOUT'
    assert asyncio.run(tool(lambda r: httpx.Response(200, json={})).execute(elsewhere())).status == 'NEEDS_INPUT'
    args = weather().model_copy(update={'end_date': date(2026, 12, 1)})
    assert asyncio.run(tool(lambda r: pytest.fail('outside forecast horizon')).execute(args)).error_code == 'FORECAST_RANGE_UNAVAILABLE'


def test_search_is_basic_and_sourced():
    import json
    def handler(request):
        assert str(request.url) == SEARCH
        body = json.loads(request.content)
        assert body['search_depth'] == 'basic' and body['auto_parameters'] is False
        assert body['include_answer'] is False and body['include_raw_content'] is False
        return httpx.Response(200, json={'results': [dict(title='Festival', url='https://example.org/event', content='Event announced')]})
    args = TravelInformationArgs(kind='web_search', query='Festival Đà Lạt 2026')
    assert asyncio.run(tool(handler, tavily_api_key='test').execute(args)).facts['sources'][0]['excerpt'] == 'Event announced'
    assert asyncio.run(tool(lambda r: pytest.fail('missing key'), tavily_api_key=None).execute(args)).error_code == 'TAVILY_NOT_CONFIGURED'
    assert asyncio.run(tool(lambda r: httpx.Response(200, json={'results': []}), tavily_api_key='test').execute(args)).error_code == 'NO_DATA'


def test_catalog_coordinates_are_reused():
    reader = SimpleNamespace(read_details=AsyncMock(return_value=PlaceDetailsResult(status='FOUND', requested_fields=['coordinates'],
        place=dict(place_id='p1', name='Venue', latitude=11.94, longitude=108.44))))
    instance = tool(lambda r: forecast(r) if str(r.url).startswith(FORECAST) else pytest.fail('geocoding venue'))
    from ai.tools.places.get_place_details import PlaceDetailsTool
    resolver = SimpleNamespace(resolve=AsyncMock(return_value=dict(place_id='p1')))
    context = SimpleNamespace(place_refs=(), content='Venue')
    instance.places = PlaceDetailsTool(context, reader, resolver)
    args = TravelInformationArgs(kind='weather', place=dict(place_name='Venue'),
        start_date=date(2026, 11, 4), end_date=date(2026, 11, 4))
    result = asyncio.run(instance.execute(args))
    assert result.status == 'COMPLETED'
    reader.read_details.assert_awaited_once()


def test_chat_passes_only_composer_contract(monkeypatch):
    import ai.orchestration.llm_orchestrator as module
    monkeypatch.setattr(module, 'TravelInformationTool', lambda context, settings, *a:
        TravelInformationTool(context, settings, transport=httpx.MockTransport(forecast)))
    decision = finish('compose_results')
    instruction = 'So sánh nhiệt độ và khả năng mưa trong bảng Markdown, bằng tiếng Việt.'
    decision['output']['response_instruction'] = instruction
    composer = MockLLMAdapter([dict(kind='final', output={'text': 'Dự báo có nguồn'})])
    call = dict(kind='tools', tool_calls=[dict(id='weather', name='get_travel_information',
                arguments=weather().model_dump(mode='json'))])
    result = chat(workflow(), 'Thời tiết Đà Lạt hôm nay?', call, decision, composer=composer)
    assert result.reply == 'Dự báo có nguồn' and result.error is None
    payload = composer.requests[0].messages[1]['content']
    assert set(payload) == {'purpose', 'response_instruction', 'status', 'facts', 'warnings'}
    assert payload['response_instruction'] == instruction
    assert payload['facts']['sources']


def test_chat_failure_does_not_compose(monkeypatch):
    import ai.orchestration.llm_orchestrator as module
    monkeypatch.setattr(module, 'TravelInformationTool', lambda context, settings, *a:
        TravelInformationTool(context, settings, transport=httpx.MockTransport(lambda r: httpx.Response(429))))
    composer = MockLLMAdapter([])
    call = dict(kind='tools', tool_calls=[dict(id='weather', name='get_travel_information',
                arguments=weather().model_dump(mode='json'))])
    from ai.workflows.turns import DestinationConsultation
    consultation = DestinationConsultation()
    result = chat(workflow(), 'Thời tiết Đà Lạt hôm nay?', call, composer=composer,
                  consultation=consultation)
    assert result.error == 'QUOTA_EXCEEDED' and composer.requests == []
    assert result.consultation == consultation


def test_bad_weather_payload_is_not_used():
    def handler(request):
        if str(request.url).startswith(GEOCODE):
            return forecast(request)
        return httpx.Response(200, json={'daily': {'time': ['2026-11-04']}})
    assert asyncio.run(tool(handler).execute(weather())).error_code == 'NO_DATA'
    assert asyncio.run(tool(lambda r: httpx.Response(200, json=[])).execute(weather())).error_code == 'INVALID_PROVIDER_DATA'


def test_brief_weather_ends_after_one_model_call(monkeypatch):
    import ai.orchestration.llm_orchestrator as module
    monkeypatch.setattr(module, 'TravelInformationTool', lambda context, settings, *a:
        TravelInformationTool(context, settings, transport=httpx.MockTransport(forecast)))
    args = weather(response_mode='brief_weather')
    call = dict(kind='tools', tool_calls=[dict(id='weather', name='get_travel_information',
                arguments=args.model_dump(mode='json'))])
    llm, composer = MockLLMAdapter([call]), MockLLMAdapter([])
    turn = chat(workflow(), 'Thời tiết Đà Lạt hôm nay?', llm=llm, composer=composer)
    assert turn.error is None and turn.tool_status == 'COMPLETED'
    assert len(llm.requests) == 1 and composer.requests == []
    assert '**Thấp nhất:** 16°C' in turn.reply
    assert '**Cao nhất:** 24°C' in turn.reply
    assert '**Xác suất mưa cao nhất trong ngày:** 60%' in turn.reply
    assert '04/11/2026' in turn.reply and 'Open-Meteo' in turn.reply
    assert 'WMO' not in turn.reply
    assert '\n\n- **Thấp nhất:**' in turn.reply


def test_brief_weather_rejects_incompatible_mode_and_keeps_missing_values():
    from pydantic import ValidationError
    from ai.orchestration.weather_response import render_weather
    with pytest.raises(ValidationError):
        TravelInformationArgs(kind='web_search', query='festival', response_mode='brief_weather')
    with pytest.raises(ValidationError):
        TravelInformationArgs(kind='weather', city='Đà Lạt', response_mode='brief_weather',
            start_date=date(2026, 11, 4), end_date=date(2026, 11, 5))
    result = asyncio.run(tool(forecast).execute(weather(response_mode='brief_weather')))
    result.facts['daily'][0]['temperature_2m_min'] = None
    result.facts['daily'][0]['weather_code'] = 1234
    before = result.model_dump()
    text = render_weather(result)
    assert '**Thấp nhất:** Chưa có dữ liệu' in text
    assert 'Chưa có mô tả thời tiết' in text
    assert result.model_dump() == before


@pytest.mark.parametrize('area_id', sorted(AREA_CITIES))
@pytest.mark.parametrize('country_code', [None, 'VN'])
def test_catalog_cities_use_verified_coordinates_without_geocoding(area_id, country_code):
    requests = []

    def handler(request):
        requests.append(request)
        return forecast(request)

    args = elsewhere(AREA_CITIES[area_id], country_code=country_code)
    result = asyncio.run(tool(handler).execute(args))
    geoname_id, latitude, longitude = AREA_COORDINATES[area_id]
    assert result.status == 'COMPLETED' and result.facts['location'] == AREA_CITIES[area_id]
    assert [str(request.url).split('?')[0] for request in requests] == [FORECAST]
    assert (float(requests[0].url.params['latitude']), float(requests[0].url.params['longitude'])) == (latitude, longitude)
    assert result.facts['sources'][0] == {'title': 'GeoNames', 'url': f'https://www.geonames.org/{geoname_id}'}
    assert not any('Geocoding' in source['title'] for source in result.facts['sources'])


def test_every_catalog_city_has_coordinates():
    assert AREA_COORDINATES.keys() == AREA_CITIES.keys()


def test_other_countries_and_cities_still_use_geocoding():
    def places(*rows):
        return lambda request: (httpx.Response(200, json={'results': list(rows)})
                                if str(request.url).startswith(GEOCODE) else forecast(request))

    french = dict(name='Hue', country_code='FR', latitude=48.1, longitude=2.5)
    result = asyncio.run(tool(places(french)).execute(elsewhere('Huế', country_code='FR')))
    assert (result.facts['latitude'], result.facts['sources'][0]['title']) == (48.1, 'Open-Meteo Geocoding')
    twin = dict(name='Buôn Ma Thuột', country_code='VN', latitude=1, longitude=1)
    result = asyncio.run(tool(places(twin, twin)).execute(elsewhere()))
    assert result.error_code == 'LOCATION_UNRESOLVED'


def test_model_is_told_that_web_search_takes_only_a_query():
    from pydantic import ValidationError
    from ai.prompts.orchestrator import DESTINATION_PROMPT, TRAVEL_INFORMATION_PROMPT

    schema = TravelInformationArgs.model_json_schema()['properties']
    for field, value in dict(city='Đà Lạt', country_code='VN', place=dict(place_name='Ga Đà Lạt'),
                             start_date='2027-01-15', end_date='2027-01-17').items():
        assert 'Must be null for web_search' in schema[field]['description']
        assert field in TRAVEL_INFORMATION_PROMPT
        with pytest.raises(ValidationError, match='web_search requires only query'):
            TravelInformationArgs(kind='web_search', query='Ga Đà Lạt', **{field: value})
    assert 'takes priority over the web_search rule' in DESTINATION_PROMPT
