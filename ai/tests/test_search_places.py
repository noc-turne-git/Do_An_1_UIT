"""search_places: filters, ranking, follow-ups and the read-only boundary. Offline."""
import asyncio
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from ai.agents.llm import MockLLMAdapter
from ai.agents.llm.openai import strict_schema
from ai.config import AISettings
from ai.orchestration.context import TurnContext
from ai.orchestration.search_response import render_search
from ai.schemas.place_contracts import (
    InterestOption,
    PlaceDetailsData, PlaceDetailsResult, PlacePrice, PlaceReference, PlaceResolution,
)
from ai.schemas.search_tools import SearchHit, SearchPlacesArgs
from ai.tools.places import search_places as module
from ai.tools.places.search_places import SearchPlacesTool, catalog_areas, embed_query
from orchestrator_support import chat, finish, planning_call
from shared.contracts import TripRequest
from shared.errors import ApplicationError
from test_destination_resolution import request
from test_graph_workflow import workflow


def hit(key, *, low=None, high=None, distance=None, embedded=True, **place):
    price = PlacePrice(min=low, max=high, currency='VND', unit='VND_PER_ROOM_NIGHT',
                       source_status='ESTIMATED') if low is not None else None
    return SearchHit(distance_km=distance, embedded=embedded, place=PlaceDetailsData(**{
        'place_id': key, 'name': key.title(), 'area_id': 'da_lat', 'rating': 4.0, 'rating_count': 100,
        'price': price, **place}))


class Reader:
    """Applies only the exclusion filter. The SQL filters are covered against PostgreSQL."""
    def __init__(self, *hits, distances=None):
        self.hits, self.distances = hits, distances or {}
        self.filters = []

    async def search_places(self, **filters):
        self.filters.append(filters)
        return [item for item in self.hits if item.place.place_id not in filters['exclude_ids']]

    async def search_distances(self, ids, vector, model):
        return {key: self.distances[key] for key in ids if key in self.distances}

    async def read_details(self, place_id, fields):
        return PlaceDetailsResult(status='FOUND', requested_fields=fields, place=PlaceDetailsData(
            place_id=place_id, name='Khách sạn A', area_id='da_lat', latitude=11.94, longitude=108.44))


async def resolve(selector, references, fields):
    known = {ref.reference_id: ref.place_id for ref in references}
    return PlaceResolution(place_id=known.get(selector.reference_id) or selector.place_name)


def context(**kwargs):
    return TurnContext('Tìm', [], 'test', 'conversation', date(2026, 12, 26), **kwargs)


def tool(reader, ctx=None, **kwargs):
    kwargs.setdefault('embed', AsyncMock(side_effect=AssertionError('no embedding is needed')))
    return SearchPlacesTool(ctx or context(), reader, SimpleNamespace(resolve=resolve), AISettings(_env_file=None), **kwargs)


def search(searcher, **args):
    return asyncio.run(searcher.execute(SearchPlacesArgs(**args)))


def ids(result):
    return [item.place.place_id for item in result.items]


# Hard filters

@pytest.mark.parametrize('exclusive,expected', [(True, ['under']), (False, ['edge', 'under'])])
def test_price_condition_covers_the_whole_published_range(exclusive, expected):
    reader = Reader(hit('under', low=300000, high=450000), hit('edge', low=400000, high=500000),
                    hit('straddle', low=450000, high=650000), hit('over', low=600000, high=700000), hit('unknown'))
    result = search(tool(reader), area='Đà Lạt', categories=['hotel'], max_price_vnd=500000,
                    max_price_exclusive=exclusive)
    assert sorted(ids(result)) == expected
    assert (result.price_straddles, result.price_unknown) == (3 - len(expected), 1)


def test_minimum_price_and_contradicting_bounds():
    reader = Reader(hit('low', low=100000, high=200000), hit('mid', low=300000, high=400000))
    assert ids(search(tool(reader), area='Đà Lạt', min_price_vnd=300000)) == ['mid']
    with pytest.raises(ValidationError):
        SearchPlacesArgs(min_price_vnd=2, max_price_vnd=1)


def test_closing_hours_matter_only_when_requested():
    def hours(open_, close):
        return {'weekly_schedule': [{'weekday': day, 'open': open_, 'close': close, 'is_closed': False}
                                    for day in range(1, 8)]}
    reader = Reader(hit('day', opening_hours=hours('08:00', '17:00')), hit('night', opening_hours=hours('18:00', '02:00')),
                    hit('unknown'))
    searcher = tool(reader, now=lambda: datetime(2026, 12, 26, 1, 0))
    assert len(ids(search(searcher, area='Đà Lạt'))) == 3
    late = search(searcher, area='Đà Lạt', open_now=True)
    assert ids(late) == ['night'] and late.hours_unknown == 1
    assert ids(search(searcher, area='Đà Lạt', open_time='09:00')) == ['day']


def test_near_uses_three_km_and_orders_by_distance():
    reader = Reader(hit('far', distance=2.5, rating=5), hit('close', distance=.4, rating=3))
    hotel = PlaceReference(place_id='hotel', name='Khách sạn A', reference_id='catalog:1', source='catalog')
    result = search(tool(reader, context(place_refs=(hotel,))), categories=['restaurant'], near={'reference_id': 'catalog:1'})
    assert ids(result) == ['close', 'far']
    filters = reader.filters[0]
    assert filters['radius_km'] == 3 and filters['origin'] == (11.94, 108.44) and filters['area_id'] is None
    assert filters['exclude_ids'] == ['hotel']


def test_unknown_reference_asks_the_model_for_one_correction():
    result = search(tool(Reader()), near={'place_id': 'invented'})
    assert result.error_code == 'INVALID_PLACE_BINDING' and result.validation_error.field == 'near.place_id'


# Area

def test_area_falls_back_to_the_trip_then_asks():
    seed = TripRequest.model_validate(request('EXPLICIT'))
    reader = Reader(hit('a'))
    assert search(tool(reader, context(seed=seed)), categories=['hotel']).area_id == catalog_areas(seed.destination.city)[0]
    assert search(tool(reader), categories=['hotel']).needs == 'area'
    assert search(tool(reader), area='Lâm Đồng').needs == 'area'  # Two catalog cities.
    assert search(tool(reader), area='Paris').reason == 'AREA_NOT_IN_CATALOG'
    assert catalog_areas('Đà Lạt, Lâm Đồng') == ['da_lat']


# Ranking

def test_plain_filters_never_request_an_embedding():
    result = search(tool(Reader(hit('a', rating=3), hit('b', rating=5))), area='Đà Lạt', categories=['cafe'])
    assert result.mode == 'filter' and ids(result) == ['b', 'a']


def test_semantic_query_combines_vectors_with_words_and_drops_places_without_evidence():
    reader = Reader(hit('view', description='Quán ngắm đồi thông'), hit('old', description='Quán trong căn nhà cổ'),
                    hit('blank', description='Quán', embedded=False, rating=5), distances={'view': .2, 'old': .7})
    result = search(tool(reader, embed=AsyncMock(return_value=[1.])), area='Đà Lạt', semantic_query='quán view đẹp')
    assert result.mode == 'hybrid' and ids(result) == ['view', 'old'] and result.quality_unknown == 1
    assert result.warnings == ['QUALITY_UNVERIFIED']


@pytest.mark.parametrize('failure', [
    ApplicationError('place_embedding_unavailable', 'down', retryable=True),
    ApplicationError('place_embedding_not_configured', 'missing'), TimeoutError()])
def test_embedding_failure_falls_back_to_keywords(failure):
    reader = Reader(hit('view', description='Quán có view đồi thông'), hit('old', description='Quán cổ, review tốt'))
    result = search(tool(reader, embed=AsyncMock(side_effect=failure)), area='Đà Lạt', semantic_query='quán view đẹp',
                    keywords=['view', 'ngắm cảnh'])
    assert result.mode == 'keyword' and ids(result) == ['view'] and 'EMBEDDING_UNAVAILABLE' in result.warnings


def test_a_new_quality_drops_the_earlier_keywords():
    reader = Reader(hit('view', description='Có view đồi'), hit('kids', description='Khu chơi cho trẻ em'))
    embed = AsyncMock(side_effect=TimeoutError())
    first = search(tool(reader, embed=embed), area='Đà Lạt', semantic_query='view đẹp', keywords=['view'])
    assert ids(first) == ['view']
    second = search(tool(reader, context(search_context=first.context), embed=embed), continue_previous='refine',
                    semantic_query='trẻ em')
    assert ids(second) == ['kids'] and second.context.criteria.keywords is None


def test_refining_can_drop_a_condition_and_show_places_again():
    reader = Reader(hit('view', description='Có view đồi'), hit('plain', rating=5))
    first = search(tool(reader, embed=AsyncMock(side_effect=TimeoutError())), area='Đà Lạt', semantic_query='view đẹp',
                   keywords=['view'])
    ctx = context(search_context=first.context)
    second = search(tool(reader, ctx), continue_previous='refine', drop_criteria=['semantic_query'], sort_by='rating')
    assert ids(second) == ['plain', 'view'] and second.mode == 'filter' and second.skipped_shown == 0
    assert ids(search(tool(reader, ctx), continue_previous='more', drop_criteria=['semantic_query'])) == ['plain']
    with pytest.raises(ValidationError):
        SearchPlacesArgs(drop_criteria=['sort_by'])


def test_slow_embedding_is_abandoned(monkeypatch):
    monkeypatch.setattr(module, 'EMBEDDING_TIMEOUT_SECONDS', .01)
    result = search(tool(Reader(hit('a')), embed=lambda *_: asyncio.sleep(5)), area='Đà Lạt', semantic_query='view đẹp')
    assert 'EMBEDDING_UNAVAILABLE' in result.warnings


def test_repeated_query_reuses_its_vector(monkeypatch):
    calls = AsyncMock(return_value=[[1.]])
    monkeypatch.setattr(module, 'embed_texts', calls)
    monkeypatch.setattr(module, '_vectors', module.OrderedDict())
    settings = AISettings(_env_file=None)
    assert [asyncio.run(embed_query(settings, 'view đẹp')) for _ in range(2)] == [[1.], [1.]]
    calls.assert_awaited_once()


def test_favorites_and_preferences_only_nudge_the_order():
    reader = Reader(hit('a', taxonomy_tags=['restaurant']), hit('b', taxonomy_tags=['restaurant']),
                    hit('top', rating=5, rating_count=5000, taxonomy_tags=['restaurant']))
    result = search(tool(reader, favorites=lambda keys: {'b'}), area='Đà Lạt', categories=['restaurant'])
    assert ids(result) == ['top', 'b', 'a']


def test_preferences_choose_categories_or_state_that_none_applies():
    reader = Reader(hit('a'))
    saved = [InterestOption(id='coffee', label='Quán cà phê', categories=['cafe'])]
    search(tool(reader, preferences=lambda: saved), area='Đà Lạt', use_preferences=True)
    assert reader.filters[-1]['categories'] == ['cafe']
    search(tool(reader, preferences=lambda: saved), area='Đà Lạt', use_preferences=True, categories=['museum'])
    assert reader.filters[-1]['categories'] == ['museum']
    guest = search(tool(reader), area='Đà Lạt', use_preferences=True)
    assert guest.needs == 'criteria' and guest.warnings == ['PREFERENCES_UNAVAILABLE']


SAVED = [InterestOption(id='outdoors', label='Hoạt động ngoài trời'),
         InterestOption(id='shopping', label='Mua sắm', categories=['shopping_market']),
         InterestOption(id='food', label='Ăn uống', categories=['cafe', 'local_food'])]


def interest_question(reader, **args):
    return search(tool(reader, preferences=lambda: SAVED), area='Đà Lạt', use_preferences=True, **args)


def test_general_preference_search_asks_which_interest_first():
    reader = Reader(hit('a'))
    asked = interest_question(reader, limit=3)
    assert asked.needs == 'interests' and asked.context.pending == 'interests' and not reader.filters
    text = render_search(asked)
    assert 'ở Đà Lạt' in text and '1. Tất cả\n2. Hoạt động ngoài trời\n3. Mua sắm\n4. Ăn uống' in text


@pytest.mark.parametrize('args', [{'categories': ['museum']}, {'name_query': 'Hòa Bình'}, {'interest_ids': ['all']}])
def test_specific_request_is_not_asked_about_interests(args):
    assert interest_question(Reader(hit('a')), **args).status == 'COMPLETED'


def test_picked_interests_keep_the_first_request_and_are_not_asked_again():
    reader = Reader(*(hit(f'p{index}') for index in range(5)))
    asked = interest_question(reader, limit=2, min_rating=3.5)

    def follow(previous, **args):
        return search(tool(reader, context(search_context=previous.context), preferences=lambda: SAVED), **args)

    first = follow(asked, continue_previous='refine', interest_ids=['shopping'])
    assert len(first.items) == 2 and first.context.pending is None
    assert reader.filters[-1]['categories'] == ['shopping_market'] and reader.filters[-1]['min_rating'] == 3.5
    more = follow(first, continue_previous='more')
    assert more.status == 'COMPLETED' and not set(ids(first)) & set(ids(more))
    # The model supplies categories for an interest without a catalog mapping.
    outdoors = follow(more, continue_previous='refine', interest_ids=['outdoors'], categories=['nature_scenery'])
    assert reader.filters[-1]['categories'] == ['nature_scenery'] and outdoors.warnings == []
    assert follow(asked, continue_previous='refine', interest_ids=['outdoors']).needs == 'criteria'
    everything = follow(asked, continue_previous='refine', interest_ids=['all'])
    assert everything.status == 'COMPLETED'
    assert reader.filters[-1]['categories'] == ['cafe', 'local_food', 'shopping_market']


def test_interest_ids_must_belong_to_the_question():
    asked = interest_question(Reader(hit('a')))
    wrong = search(tool(Reader(hit('a')), context(search_context=asked.context), preferences=lambda: SAVED),
                   continue_previous='refine', interest_ids=['beach'])
    assert wrong.error_code == 'INVALID_INTEREST_SELECTION' and wrong.retryable
    assert wrong.validation_error.valid_reference_ids == ['all', 'outdoors', 'shopping', 'food']
    for bad in ({'interest_ids': ['all', 'food']}, {'interest_ids': ['food', 'food']},
                {'interest_ids': ['food'], 'use_preferences': False}):
        with pytest.raises(ValidationError):
            SearchPlacesArgs(**bad)


# Chat boundary

def call(call_id='s', **arguments):
    return dict(kind='tools', tool_calls=[dict(id=call_id, name='search_places', arguments=arguments)])


def ask(reader, *script, last=None, llm=None, graph=None, **kwargs):
    graph = graph or workflow()
    graph.run_turn = AsyncMock(side_effect=AssertionError('a search started planning'))
    if last is not None:
        kwargs.update(search_context=last.place_lookup.search, place_refs=tuple(last.place_lookup.search.results))
    return chat(graph, 'Tìm quán', llm=llm or MockLLMAdapter(script), composer=MockLLMAdapter([]), place_reader=reader,
                place_resolver=SimpleNamespace(resolve=resolve), **kwargs)


def test_provider_schema_is_closed():
    schema = strict_schema(SearchPlacesArgs.model_json_schema())
    assert schema['additionalProperties'] is False and set(schema['required']) == set(schema['properties'])


def test_follow_up_keeps_conditions_and_never_repeats_places():
    reader = Reader(*(hit(f'p{index}') for index in range(7)))
    llm = MockLLMAdapter([call(area='Đà Lạt', categories=['cafe'], min_rating=3.5)])
    first = ask(reader, llm=llm)
    assert first.tool_status == 'COMPLETED' and len(llm.requests) == 1
    assert 'Bạn có thể yêu cầu xem thêm' in first.reply
    llm = MockLLMAdapter([call(continue_previous='more')])
    second = ask(reader, llm=llm, last=first)
    projected = llm.requests[0].messages[-1]['content']
    assert projected['search_context']['criteria']['area'] == 'Đà Lạt' and projected['search_context']['shown'] == 5
    assert projected['place_refs'][1]['position'] == 2
    shown = [{ref.place_id for ref in turn.place_lookup.search.results} for turn in (first, second)]
    assert len(shown[1]) == 2 and not shown[0] & shown[1]
    assert reader.filters[-1]['min_rating'] == 3.5 and 'Mình tìm được 2 địa điểm khác' in second.reply
    assert '?' not in second.reply
    third = ask(reader, call(continue_previous='more'), last=second)
    assert third.tool_status == 'NO_RESULTS' and third.place_lookup.search.results == second.place_lookup.search.results


def test_interest_answer_reaches_the_model_with_the_question_numbers():
    reader = Reader(hit('a'))
    first = ask(reader, call(area='Đà Lạt', use_preferences=True), search_preferences=lambda: SAVED)
    assert first.tool_status == 'NEEDS_INPUT' and 'theo mục nào?' in first.reply
    llm = MockLLMAdapter([call(continue_previous='refine', interest_ids=['beach']),
                          call('again', continue_previous='refine', interest_ids=['shopping'])])
    second = ask(reader, llm=llm, last=first, search_preferences=lambda: SAVED)
    projected = llm.requests[0].messages[-1]['content']['search_context']
    assert projected['open_question'] == 'interests'
    assert projected['interest_options'][2] == {'number': 3, 'id': 'shopping', 'label': 'Mua sắm'}
    assert second.tool_status == 'COMPLETED' and len(llm.requests) == 2


def test_search_keeps_an_open_planning_question_and_the_trip():
    graph = workflow()
    previous = chat(graph, 'Lập lịch', planning_call()).run
    before = previous.model_dump(mode='json')
    turn = ask(Reader(hit('a')), call(area='Đà Lạt'), graph=graph, previous=previous)
    assert turn.tool_status == 'COMPLETED' and turn.planning is False
    assert turn.run.model_dump(mode='json') == before
    assert turn.request == previous.outputs['request_parser']


def test_rejected_arguments_are_corrected_once_by_the_model():
    reader = Reader(hit('a'))
    fixed = ask(reader, call(area='Đà Lạt', limit=50), call('again', area='Đà Lạt', limit=5))
    assert fixed.tool_status == 'COMPLETED'
    lost = ask(reader, call(continue_previous='more'), call('again', continue_previous='more'))
    assert lost.error == 'NO_PREVIOUS_SEARCH'
    other = ask(reader, call(area='Đà Lạt', limit=50), planning_call())
    assert other.error and 'Mình chưa xác thực được yêu cầu tìm kiếm' in other.reply


def test_reply_shows_stored_facts_and_the_limits_of_the_data():
    reader = Reader(hit('a', name='Quán *A*', low=100000, high=200000, description='View đồi'), hit('b', low=1, high=900000),
                    hit('c'))
    turn = ask(reader, call(area='Đà Lạt', categories=['cafe'], max_price_vnd=300000, max_price_exclusive=True, limit=5))
    assert 'Mình tìm được 1 địa điểm: quán cà phê, tại Đà Lạt, giá dưới 300.000đ.' in turn.reply
    assert r'**Quán \*A\*** — 4/5 (100 đánh giá) · 100.000–200.000đ/phòng/đêm (ước tính)' in turn.reply
    assert 'Mình không đưa vào' not in turn.reply and 'nơi chưa có giá' not in turn.reply
    assert '1/5 địa điểm' in turn.reply and '380.000đ' in turn.reply
    assert turn.search_results.items[0].place.name == 'Quán *A*'
    assert turn.search_results.text == turn.reply


@pytest.mark.parametrize('flags,intro,note', [
    ((None, False, None), 'theo lịch đã lưu (chưa xác minh).', 'Mình chưa xác minh được giờ mở cửa ngày 02/01/2027, bạn'),
    ((True, None, None), 'theo lịch đã lưu.', 'Mình chưa xác minh được giờ mở cửa ngày 02/01/2027 của 2/3 địa điểm, bạn'),
    ((True, True, True), 'theo lịch đã lưu.', 'Giờ mở cửa lấy theo lịch đã lưu, bạn'),
])
def test_reply_about_opening_hours_follows_the_verification_flag(flags, intro, note):
    hours = {'weekly_schedule': [{'weekday': day, 'open': '08:00', 'close': '17:00', 'is_closed': False}
                                 for day in range(1, 8)]}
    reader = Reader(*(hit(f'm{index}', opening_hours=hours, opening_hours_verified=flag)
                      for index, flag in enumerate(flags)))
    turn = ask(reader, call(area='Huế', categories=['museum'], open_on='2027-01-02'))
    assert f'Mình tìm được 3 địa điểm: bảo tàng, tại Huế, mở cửa ngày 02/01/2027 {intro}' in turn.reply
    assert note in turn.reply
    assert turn.search_results.introduction in turn.reply and note in turn.search_results.conclusion


def test_shortfall_suggests_a_price_change_but_never_changes_the_search():
    reader = Reader(hit('a', low=30000, high=60000), hit('b', low=40000, high=80000), hit('unknown'))
    turn = ask(reader, call(area='Đà Lạt', categories=['cafe'], max_price_vnd=60000, limit=3))
    assert '1/3 địa điểm' in turn.reply and '80.000đ' in turn.reply
    assert [item.place.place_id for item in turn.search_results.items] == ['a']
    assert turn.place_lookup.search.criteria.max_price_vnd == 60000
    assert 'đồng ý' in turn.reply


def test_enough_results_never_asks_to_relax_even_when_other_places_were_excluded():
    reader = Reader(hit('a', low=30000, high=60000), hit('b', low=40000, high=80000), hit('unknown'))
    turn = ask(reader, call(area='Đà Lạt', max_price_vnd=60000, limit=1))
    assert '?' not in turn.reply and '80.000đ' not in turn.reply
    assert turn.search_results.conclusion == ''


def test_default_page_size_does_not_create_a_shortfall_requirement():
    turn = ask(Reader(hit('a', low=30000, high=60000)), call(area='Đà Lạt', max_price_vnd=60000))
    assert '?' not in turn.reply and turn.search_results.conclusion == ''


def test_empty_results_only_suggest_applied_conditions():
    turn = ask(Reader(), call(area='Đà Lạt', min_rating=4.5, open_time='09:00', limit=3))
    assert turn.tool_status == 'NO_RESULTS' and turn.search_results.items == []
    assert '0/3 địa điểm' in turn.reply and '4/5' in turn.reply and 'thời gian ghé' in turn.reply
    assert 'mức giá' not in turn.reply and 'bán kính' not in turn.reply


def test_follow_up_shortfall_uses_inherited_conditions():
    first = ask(Reader(hit('a', low=30000, high=50000)), call(area='Đà Lạt', max_price_vnd=60000, limit=3))
    second = ask(Reader(), call(continue_previous='more'), last=first)
    assert '80.000đ' in second.reply and second.place_lookup.search.criteria.max_price_vnd == 60000


def test_search_cards_keep_catalog_photos_and_plain_text_fallback():
    photos = [{'url': 'https://example.org/cafe.jpg', 'attributions': ['Catalog']}]
    turn = ask(Reader(hit('a', photos=photos)), call(area='Đà Lạt', limit=1))
    assert turn.search_results.items[0].place.photos[0].url == photos[0]['url']
    assert '**A**' in turn.reply and turn.search_results.text == turn.reply


def test_catalog_outage_is_reported():
    reader = Reader()
    reader.search_places = AsyncMock(side_effect=ApplicationError('CATALOG_UNAVAILABLE', 'down', retryable=True))
    turn = ask(reader, call(area='Đà Lạt'))
    assert turn.error == 'CATALOG_UNAVAILABLE' and turn.place_lookup.search is None


def test_search_is_offered_only_with_a_catalog():
    llm = MockLLMAdapter([finish('conversation')])
    chat(workflow(), 'Tìm quán', llm=llm)
    assert 'search_places' not in {spec['name'] for spec in llm.requests[0].tools}
