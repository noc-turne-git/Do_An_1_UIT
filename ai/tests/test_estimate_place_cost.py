"""estimate_place_cost: arithmetic, chat context and the read-only boundary. Offline."""
import asyncio
import json
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from pydantic import ValidationError

from ai.agents.budget.contracts import CatalogPrice, PriceStatus, Unit
from ai.agents.budget.quote import PRICE_GROUPS, area_meal_rate, quote_place, total_items
from ai.agents.llm import MockLLMAdapter
from ai.config import AISettings
from ai.orchestration.cost_response import _item
from ai.schemas.cost_tools import CostParty, EstimatePlaceCostArgs
from ai.schemas.place_contracts import PlaceDetailsData, PlaceDetailsResult, PlaceReference, PlaceResolution
from ai.tools.budget.estimate_place_cost import EstimatePlaceCostTool
from ai.tools.travel_information import TravelInformationTool
from orchestrator_support import chat, finish, planning_call
from shared.contracts import TripRequest
from shared.errors import ApplicationError
from test_budget_prices import published_payload
from test_budget_published_conditions import ha_long_tariff, reviewed
from test_destination_resolution import request
from test_graph_workflow import workflow

HOTEL_PRICE = {
    'min': 442000, 'max': 650000, 'currency': 'VND', 'price_status': 'ESTIMATED',
    'hotel_budget': {'unit': 'VND_PER_ROOM_NIGHT', 'reference_occupancy': 2, 'reference_room_type': 'DOUBLE',
                     'nightly_cost_vnd': 546000, 'confidence': 'LOW', 'source_urls': ['https://example.com/hotel'],
                     'method': 'PUBLISHED_RANGE', 'note': 'Nightly room rate.'},
}


def row(place_id, price, taxonomy='museum', name=None, area='da_lat'):
    return CatalogPrice(place_id=place_id, name=name or place_id.title(), area_id=area, primary_taxonomy=taxonomy,
                        category='hotel' if taxonomy == 'hotel' else None, types=[], taxonomy_tags=[taxonomy], price=price)


def published(payload):
    return {'agent_c_budget': payload}


def meal(low=50000, high=80000, **rate):
    return published(published_payload(min_vnd=low, max_vnd=high, **rate))


def ticket(low=100000, high=100000, **rate):
    return published(published_payload(min_vnd=low, max_vnd=high, **{
        'unit': 'VND_PER_PERSON_VISIT', 'service_scope': 'admission', 'price_status': 'DOCUMENTED_PRICE', **rate}))


def citadel():
    return published(reviewed(
        unit=Unit.VISIT, service_scope='hue_citadel_shared_admission', price_status='VERIFIED_PRICE', min_vnd=200000,
        max_vnd=200000, requires_conditions=True, confidence='HIGH', shared_cost_key='hue_citadel_admission',
        conditions='Vé người lớn; trẻ 7–12 tuổi 40.000 VND theo biểu'))


def party(adults=2, children=0, ages=()):
    return CostParty(adults=adults, children=children, children_ages=list(ages), source='user')


def quote(record, people, **kwargs):
    return quote_place(record, None, people, visit_date=date(2026, 12, 26), **kwargs)


ROWS = {item.place_id: item for item in (
    row('hotel', HOTEL_PRICE, 'hotel'), row('hotel2', HOTEL_PRICE, 'hotel'), row('eatery', meal(), 'restaurant'),
    row('museum', ticket()), row('mystery', None), row('citadel', citadel()), row('palace', citadel()),
)}


class Budget:
    """The two catalog reads used by the tool. Any other access fails the test."""
    def __init__(self, rows=ROWS, area_rows=()):
        self.metadata = SimpleNamespace(rows={})
        self.catalog = SimpleNamespace(
            fetch_prices=AsyncMock(side_effect=lambda ids: [rows[key] for key in ids if key in rows]),
            fetch_area_food_prices=AsyncMock(return_value=list(area_rows)))


def reader(rows=ROWS):
    def read(ids, fields):
        return {key: PlaceDetailsResult(status='FOUND', requested_fields=fields, place=PlaceDetailsData(
            place_id=key, name=rows[key].name, area_id=rows[key].area_id)) for key in ids if key in rows}
    return SimpleNamespace(read_details_batch=AsyncMock(side_effect=read))


def resolver(outcomes=None):
    """Names resolve to the lower-case ID unless a test supplies another outcome."""
    async def resolve(selectors, references, fields):
        known = {ref.reference_id: ref.place_id for ref in references}
        return [(outcomes or {}).get(item.place_name) or PlaceResolution(
            place_id=known[item.reference_id] if item.reference_id else item.place_name.lower()) for item in selectors]
    return SimpleNamespace(resolve_batch=AsyncMock(side_effect=resolve))


def call(**arguments):
    return dict(kind='tools', tool_calls=[dict(id='cost', name='estimate_place_cost', arguments=arguments)])


def ask(text, *script, composer=None, budget=None, outcomes=None, last=None, previous=None, graph=None, llm=None, settings=None, **kwargs):
    """One chat turn. `last` carries the receipt exactly like the API does."""
    graph = graph or workflow()
    graph.budget_agent = budget or Budget()
    graph.run_turn = AsyncMock(side_effect=AssertionError('a cost question started planning'))
    if last is not None:
        kwargs.update(cost_context=last.place_lookup.cost,
                      place_refs=(*last.place_lookup.choices, *last.place_lookup.recent_places))
    return chat(graph, text, llm=llm or MockLLMAdapter(script), composer=composer or MockLLMAdapter([]), previous=previous,
                place_reader=reader(), place_resolver=resolver(outcomes), settings=settings, **kwargs)


# Arithmetic

def test_lodging_multiplies_one_night_by_rooms_and_nights():
    item, _ = quote(ROWS['hotel'], party(4), nights=3)
    assert (item.total_min, item.total_max) == (2652000, 3900000)
    assert item.rooms == [2, 2] and item.price_group == 'estimated' and item.status == 'PRICED'
    assert sum(quote(ROWS['hotel'], party(5), nights=1)[0].rooms) == 5
    assert quote(ROWS['hotel'], party(4), nights=1, room_count=4)[0].total_min == 442000 * 4


def test_lodging_never_exceeds_the_occupancy_behind_the_price():
    item, _ = quote(ROWS['hotel'], party(4), nights=3, room_count=1)
    assert item.status == 'UNPRICED' and item.missing == 'room_allocation' and item.total_min is None
    assert (item.unit_min, item.unit_max) == (442000, 650000)


def test_meals_multiply_people_and_meals_without_an_unsupported_child_discount():
    assert quote(ROWS['eatery'], party(6))[0].total_max == 480000
    assert quote(ROWS['eatery'], party(6), meals=2)[0].total_min == 600000
    # Same rule as the planner: under-fives do not need their own portion.
    item, _ = quote(ROWS['eatery'], party(5, 1, [4]), meals=2)
    assert (item.total_min, item.charged_people) == (500000, 5)
    assert quote(ROWS['eatery'], party(5, 1, [5]))[0].total_min == quote(ROWS['eatery'], party(5, 1))[0].total_min == 300000


def test_missing_child_fare_uses_the_adult_fare_like_the_planner():
    item, _ = quote(ROWS['museum'], party(2, 2))
    assert (item.status, item.price_group, item.total_min, item.charged_people) == ('PRICED', 'estimated', 400000, 4)
    assert item.child_fare_estimated and not quote(ROWS['museum'], party(2))[0].child_fare_estimated


def test_unknown_child_age_keeps_the_adult_part_only():
    item, _ = quote(ROWS['citadel'], party(2, 1))
    assert (item.status, item.missing, item.total_min, item.charged_people) == ('PARTIAL', 'child_ages', 400000, 2)
    items, total, known = total_items([item], [None])
    assert total == (None, None) and known == (400000, 400000)


def test_published_child_tariff_and_missing_ages():
    record = row('curated-ha_long-616120fea2a1', published(ha_long_tariff()))
    assert quote(record, party(2, 2, [8, 10]))[0].total_min == 2 * 40000 + 2 * 10000
    fee, _ = quote(ROWS['citadel'], party(2, 1, [8]))
    assert (fee.total_min, fee.status, fee.audience_tariff) == (440000, 'PRICED', True)
    partial, _ = quote(ROWS['citadel'], party(2, 1))
    assert (partial.total_min, partial.missing) == (400000, 'child_ages')


def fares(record, people):
    item, _ = quote(record, people)
    return item, [line for line in _item(item, people) if line.startswith(('Người lớn', 'Trẻ em', 'Thành tiền', 'Cách tính'))]


def test_audience_tariff_lists_only_the_fares_of_this_party():
    record = row('curated-ha_long-616120fea2a1', published(ha_long_tariff()))
    item, lines = fares(record, party(2))
    assert item.audience_tariff and item.total_min == item.total_max == 80000
    assert lines == ['Thành tiền — 80.000đ', 'Người lớn — 40.000đ × 2 = 80.000đ']
    item, lines = fares(record, party(2, 2, [8, 10]))
    assert item.total_min == 100000
    assert lines == ['Thành tiền — 100.000đ', 'Người lớn — 40.000đ × 2 = 80.000đ', 'Trẻ em — 10.000đ × 2 = 20.000đ']


def test_shared_ticket_lists_adult_and_child_fares():
    item, lines = fares(ROWS['citadel'], party(2, 1, [8]))
    assert item.total_min == 440000
    assert lines == ['Thành tiền — 440.000đ', 'Người lớn — 200.000đ × 2 = 400.000đ', 'Trẻ em — 40.000đ × 1 = 40.000đ']
    _, lines = fares(ROWS['citadel'], party(2))
    assert lines == ['Thành tiền — 400.000đ', 'Cách tính — 200.000đ/người/lượt × 2 người']


def test_children_priced_as_adults_keep_their_own_line():
    # No stored fare covers a five-year-old, so the adult fare is used for the child.
    item, lines = fares(row('curated-ha_long-616120fea2a1', published(ha_long_tariff())), party(2, 1, [5]))
    assert item.child_fare_estimated and item.total_min == 120000
    assert lines == ['Thành tiền — 120.000đ', 'Người lớn — 40.000đ × 2 = 80.000đ', 'Trẻ em — 40.000đ × 1 = 40.000đ']


def test_an_incomplete_audience_tariff_shows_the_adult_part_once():
    item, lines = fares(row('curated-ha_long-616120fea2a1', published(ha_long_tariff())), party(2, 1))
    assert (item.status, item.missing, item.total_min) == ('PARTIAL', 'child_ages', 80000)
    assert lines == ['Người lớn — 40.000đ × 2 = 80.000đ']


def test_stored_free_admission_covers_children():
    for status in ('VERIFIED_FREE', 'ESTIMATED_FREE'):
        item, _ = quote(row('park', ticket(0, 0, price_status=status)), party(2, 2))
        assert (item.status, item.price_group, item.total_max, item.charged_people) == ('PRICED', 'free', 0, 4)


def test_shared_ticket_is_charged_once():
    quotes = [quote(ROWS[key], party(2)) for key in ('citadel', 'palace')]
    items, total, _ = total_items([item for item, _ in quotes], [key for _, key in quotes])
    assert total == (400000, 400000) and items[1].shared_with == 'Citadel'


def test_unknown_price_is_never_zero():
    items, total, known = total_items([quote(ROWS['eatery'], party(2))[0], quote(ROWS['mystery'], party(2))[0]], [None] * 2)
    assert items[1].total_min is None and items[1].price_group == 'unknown'
    assert total == (None, None) and known == (100000, 160000)


def test_every_agent_c_status_has_one_group():
    assert set(PRICE_GROUPS) == set(PriceStatus)
    assert set(PRICE_GROUPS.values()) == {'verified', 'estimated', 'free', 'unknown'}


def test_area_rate_uses_only_compatible_units():
    good = [row(f'r{i}', meal(i * 10000, i * 20000), 'restaurant') for i in (1, 2, 6)]
    other = [
        row('table', meal(900000, 900000, unit='VND_PER_GROUP_VISIT'), 'restaurant'),
        row('cafe', meal(unit='VND_PER_PERSON_DRINK', service_scope='cafe_visit'), 'restaurant', name='Cà phê X'),
        row('none', None, 'restaurant'),
        row('z-copy', meal(990000, 990000), 'restaurant', name='R1'),  # A second listing of the same venue.
    ]
    assert area_meal_rate([*good, *other], {}) == (3, 20000, 40000)
    assert area_meal_rate([*good[:2], *other], {}) == (2, None, None)


# Arguments

@pytest.mark.parametrize('arguments', [
    {}, dict(places=[dict(place_name='A')], area_meals={}), dict(places=[]),
    dict(places=[dict(place_name='A')], party_size=6, adults=2, children=2),
    dict(places=[dict(place_name='A')], party_size=2, adults=3),
    dict(places=[dict(place_name='A')], adults=2, children=1, children_ages=[3, 4]),
    dict(places=[dict(place_name='A')], adults=0),
    dict(places=[dict(place_name='A', nights=0)]),
])
def test_contradictory_arguments_are_rejected(arguments):
    with pytest.raises(ValidationError):
        EstimatePlaceCostArgs.model_validate(arguments)


# Chat turns

def test_hotel_question_reaches_the_reply_without_another_model_call():
    llm = MockLLMAdapter([call(places=[dict(place_name='Hotel', nights=3)], party_size=4)])
    turn = ask('Khách sạn này 4 người ở 3 đêm hết bao nhiêu?', llm=llm)
    assert turn.tool_status == 'COMPLETED' and turn.error is None and len(llm.requests) == 1
    for expected in ('2.652.000–3.900.000đ', '2 phòng', '3 đêm', '4 người', 'ước tính', 'https://example.com/hotel'):
        assert expected in turn.reply
    assert 'web' not in turn.reply


def test_follow_ups_keep_places_people_rooms_nights_and_meals():
    first = ask('q', call(places=[dict(place_name='Hotel', nights=3)], adults=4, room_count=4))
    saved = first.place_lookup.cost
    assert (saved.adults, saved.room_count, saved.places[0].nights) == (4, 4, 3)
    ref = dict(reference_id=first.place_lookup.recent.reference_id)

    llm = MockLLMAdapter([call(places=[dict(ref, nights=4)])])
    longer = ask('thêm một đêm thì sao', llm=llm, last=first)
    sent = llm.requests[0].messages[-1]['content']['cost_context']
    assert sent['adults'] == 4 and sent['room_count'] == 4 and sent['places'][0]['nights'] == 3
    assert f'{442000 * 4 * 4:,}'.replace(',', '.') in longer.reply

    # Meals in between do not lose the stay.
    food = ask('ăn ở Eatery 2 bữa', call(places=[dict(place_name='Eatery', meals=2)]), last=longer)
    assert f'{50000 * 4 * 2:,}'.replace(',', '.') in food.reply
    assert food.place_lookup.cost.nights == 4 and food.place_lookup.cost.room_count == 4
    back = ask('khách sạn thêm 1 người', call(places=[dict(place_name='Hotel')], adults=5), last=food)
    assert back.place_lookup.cost.places[0].nights == 4
    assert '5 người lớn' in back.reply and '3 phòng' in back.reply  # Four rooms were stated for four people.


def test_area_question_between_hotel_questions_keeps_the_hotel():
    first = ask('q', call(places=[dict(place_name='Hotel', nights=3)], adults=4))
    budget = Budget(area_rows=[row(f'r{i}', meal(), 'restaurant') for i in range(3)])
    food = ask('ăn 3 bữa', call(area_meals=dict(area='Đà Lạt', meals_per_day=3)), last=first, budget=budget)
    assert food.place_lookup.cost.places[0].reference.place_id == 'hotel' and food.place_lookup.cost.nights == 3
    assert '600.000–960.000đ' in food.reply and '3 quán' in food.reply and 'ước lượng' in food.reply


def test_current_facts_win_over_the_trip_which_stays_unchanged():
    data = request()
    data['travelers'].update(adults=2, children=0, children_ages=[])
    trip = TripRequest.model_validate(data)
    before = trip.model_dump_json()
    default = ask('q', call(places=[dict(place_name='Eatery')]), seed=trip)
    assert 'cho 2 người lớn' in default.reply and '100.000–160.000đ' in default.reply
    stated = ask('6 người thì sao', call(places=[dict(place_name='Eatery')], party_size=6), last=default, seed=trip)
    assert '300.000–480.000đ' in stated.reply
    again = ask('2 bữa', call(places=[dict(place_name='Eatery', meals=2)]), last=stated, seed=trip)
    assert '600.000–960.000đ' in again.reply  # The last estimate, not the trip's two travelers.
    assert trip.model_dump_json() == before == again.request.model_dump_json()
    # A later trip edit is newer than the estimate.
    data['travelers'].update(adults=3)
    edited = ask('giờ hết bao nhiêu', call(places=[dict(place_name='Eatery')]), last=stated,
                 seed=TripRequest.model_validate(data))
    assert '150.000–240.000đ' in edited.reply


def test_planning_state_and_open_question_are_untouched():
    previous = chat(workflow(), 'Lập lịch', planning_call()).run
    before = previous.model_dump(mode='json')
    turn = ask('q', call(places=[dict(place_name='Eatery')], party_size=2), previous=previous)
    assert turn.tool_status == 'COMPLETED' and not turn.planning
    assert turn.run.model_dump(mode='json') == before


def test_answer_to_a_cost_question_is_not_bound_to_the_open_trip_question():
    previous = chat(workflow(), 'Lập lịch', planning_call()).run
    question = previous.pending_questions[0]
    refs = dict(previous=previous, workflow_id=previous.state.request_id, episode_id=question.episode_id,
                question_id=question.question_id)
    asked = ask('Hotel hết bao nhiêu', call(places=[dict(place_name='Hotel', nights=2)]), previous=previous)
    assert asked.tool_status == 'NEEDS_INPUT' and 'số người' in asked.reply
    llm = MockLLMAdapter([call(places=[dict(place_name='Hotel')], adults=2)])
    turn = ask('2 người lớn', llm=llm, last=asked, **refs)
    assert len(llm.requests) == 1 and turn.tool_status == 'COMPLETED'
    assert '884.000–1.300.000đ' in turn.reply


def test_ambiguous_name_keeps_counts_until_the_choice():
    choices = [PlaceReference(place_id=key, name='Hotel', reference_id=f'choice:{key}', source='choice', position=i)
               for i, key in enumerate(('hotel', 'hotel2'), 1)]
    unclear = PlaceResolution(result=PlaceDetailsResult(status='NEEDS_CHOICE', requested_fields=['price'], choices=choices))
    first = ask('q', call(places=[dict(place_name='Dup', nights=3)], adults=4), outcomes={'Dup': unclear})
    assert first.tool_status == 'NEEDS_CHOICE' and first.place_lookup.cost.pending == 'choice'
    turn = ask('2', call(places=[dict(reference_id='choice:hotel2')]), last=first)
    assert '2.652.000–3.900.000đ' in turn.reply


@pytest.mark.parametrize('key,offered', [(None, False), ('test-key', True)])
def test_missing_price_offers_a_web_search_only_when_configured(key, offered):
    settings = AISettings(_env_file=None, tavily_api_key=key)
    turn = ask('q', call(places=[dict(place_name='Citadel')], adults=2, children=2), settings=settings)
    assert turn.tool_status == 'PARTIAL' and 'chưa phải tổng' in turn.reply and '400.000đ' in turn.reply
    assert ('trên web' in turn.reply) is offered
    assert (turn.place_lookup.cost.pending == 'web_search') is offered


MISSING_PLACE = PlaceResolution(result=PlaceDetailsResult(status='NOT_FOUND', error_code='PLACE_NOT_FOUND'))
SOURCE = dict(title='Giá vé', url='https://park.example/ve', content='Vé tiêu chuẩn 1.050.000đ/người')


@pytest.fixture
def web(monkeypatch):
    """Serve the web search offline and record every query sent to the provider."""
    import ai.orchestration.llm_orchestrator as module
    state = SimpleNamespace(queries=[], response=httpx.Response(200, json={'results': [SOURCE]}))

    def handler(sent):
        state.queries.append(json.loads(sent.content)['query'])
        return state.response
    monkeypatch.setattr(module, 'TravelInformationTool', lambda context, settings, *a:
        TravelInformationTool(context, settings, transport=httpx.MockTransport(handler)))
    return state


def wording(*texts):
    return MockLLMAdapter([dict(kind='final', output=dict(text=text)) for text in texts])


def ask_park(*, composer, text='Giá vé Park?', places=(dict(place_name='Park', area='Nha Trang'),), key='test-key', **kwargs):
    return ask(text, call(places=list(places), adults=2, answer_focus='Tổng vé cho 2 người lớn, tối đa 1,5 triệu?'),
               settings=AISettings(_env_file=None, tavily_api_key=key), outcomes={'Park': MISSING_PLACE},
               composer=composer, **kwargs)


def test_place_missing_from_the_catalog_is_priced_from_the_web_in_the_same_turn(web):
    answer = '1.050.000đ × 2 = 2.100.000đ ([park.example](https://park.example/ve))'
    composer = wording(answer)
    turn = ask_park(composer=composer)
    assert web.queries == ['Giá vé Park Nha Trang 2026']
    assert turn.error is None and turn.tool_status == 'PARTIAL' and turn.reply.endswith('\n\n---\n\n' + answer)
    assert 'Bạn có muốn' not in turn.reply and turn.place_lookup.cost.pending is None
    payload = composer.requests[0].messages[1]['content']
    assert set(payload) == {'purpose', 'response_instruction', 'status', 'facts', 'warnings'}
    assert payload['response_instruction'] == 'Tổng vé cho 2 người lớn, tối đa 1,5 triệu?'
    assert payload['facts']['party']['adults'] == 2
    assert payload['facts']['places'][0]['sources'][0]['url'] == SOURCE['url']


def test_follow_up_reuses_the_saved_sources_without_another_search(web):
    cited = f"Giá {SOURCE['url']}"
    first = ask_park(composer=wording(cited))
    # Another estimate, then a trip edit, happen in between.
    other = ask('q', call(places=[dict(place_name='Eatery')], adults=2), last=first)
    data = request()
    data['travelers'].update(adults=3)
    llm = MockLLMAdapter([call(places=[dict(place_name='PARK', area='Nha Trang')], adults=3)])
    composer = wording(cited)
    again = ask('3 người thì sao', llm=llm, last=other, seed=TripRequest.model_validate(data), composer=composer,
                settings=AISettings(_env_file=None, tavily_api_key='test-key'), outcomes={'PARK': MISSING_PLACE})
    assert len(web.queries) == 1 and again.error is None
    assert composer.requests[0].messages[1]['content']['facts']['party']['adults'] == 3
    sent = llm.requests[0].messages[-1]['content']['cost_context']['web_prices'][0]
    assert sent['place_name'] == 'Park' and 'sources' not in sent
    # The same name in another city is another place.
    ask_park(composer=wording(cited), places=[dict(place_name='Park', area='Phú Quốc')], last=again)
    assert len(web.queries) == 2


def test_web_prices_never_enter_the_catalog_total(web):
    turn = ask_park(composer=wording(f"Giá {SOURCE['url']}"),
                    places=[dict(place_name='Eatery'), dict(place_name='Park', area='Nha Trang')])
    assert 'Phần đã biết là 100.000–160.000đ.' in turn.reply and 'chưa phải tổng' in turn.reply


@pytest.mark.parametrize('response', [httpx.Response(429), httpx.Response(200, json={'results': []})])
def test_failed_web_search_keeps_the_estimate_and_does_not_offer_the_same_search(web, response):
    web.response = response
    turn = ask_park(composer=MockLLMAdapter([]))
    assert turn.tool_status == 'PARTIAL' and 'chưa tra được giá trên web' in turn.reply
    assert 'Bạn có muốn' not in turn.reply and turn.place_lookup.cost.web_prices == []


def test_no_web_search_without_a_key_or_before_the_party_is_known(web):
    assert 'chưa tìm thấy' in ask_park(composer=MockLLMAdapter([]), key=None).reply
    turn = ask('q', call(places=[dict(place_name='Park')]), outcomes={'Park': MISSING_PLACE},
               settings=AISettings(_env_file=None, tavily_api_key='test-key'))
    assert turn.tool_status == 'NEEDS_INPUT' and web.queries == []


def test_uncited_wording_is_returned_once_then_replaced_by_the_source_list(web):
    fixed = ask_park(composer=wording('Khoảng 1 triệu', f"Khoảng 1 triệu {SOURCE['url']}"))
    assert fixed.error is None and fixed.reply.endswith(SOURCE['url'])
    turn = ask_park(composer=wording('Khoảng 1 triệu', 'Khoảng 1 triệu'))
    assert turn.error == 'COMPOSER_FAILED' and 'Khoảng 1 triệu' not in turn.reply
    assert '[park.example](<https://park.example/ve>)' in turn.reply


def test_reply_states_that_children_use_the_adult_fare():
    turn = ask('q', call(places=[dict(place_name='Museum')], adults=2, children=2))
    assert turn.tool_status == 'COMPLETED' and '400.000đ' in turn.reply and 'theo giá người lớn' in turn.reply


def test_three_places_total_and_not_found():
    turn = ask('q', call(places=[dict(place_name='Hotel', nights=1), dict(place_name='Eatery'),
                                 dict(place_name='Museum')], adults=2))
    assert f'{442000 + 100000 + 200000:,}'.replace(',', '.') in turn.reply and turn.tool_status == 'COMPLETED'
    turn = ask('q', call(places=[dict(place_name='Eatery'), dict(place_name='Nowhere')], adults=2))
    assert turn.tool_status == 'PARTIAL' and 'chưa tìm thấy' in turn.reply


def test_rejected_arguments_are_returned_once_then_stop():
    bad = call(places=[dict(place_name='Eatery')], party_size=5, adults=2, children=2)
    good = call(places=[dict(place_name='Eatery')], adults=2, children=2)
    good['tool_calls'][0]['id'] = 'retry'
    llm = MockLLMAdapter([bad, good])
    turn = ask('q', llm=llm)
    assert turn.tool_status == 'COMPLETED'
    assert {tool['name'] for tool in llm.requests[1].tools} == {'estimate_place_cost'}
    again = call(places=[dict(place_name='Eatery')], party_size=5, adults=2, children=2)
    again['tool_calls'][0]['id'] = 'retry'
    turn = ask('q', bad, again)
    assert turn.error == 'INVALID_TOOL_ARGUMENTS' and turn.place_lookup is not None


def test_repeated_place_is_sent_back_instead_of_dropped():
    budget = Budget()
    context = SimpleNamespace(place_refs=(), content='', cost_context=None, place_choice_fields=None)
    tool = EstimatePlaceCostTool(context, reader(), resolver(), budget)
    result = asyncio.run(tool.execute(EstimatePlaceCostArgs(adults=2, places=[
        dict(place_name='Eatery', meals=1), dict(place_name='EATERY', meals=2)])))
    assert (result.error_code, result.validation_error.request_index) == ('DUPLICATE_PLACE', 2)
    budget.catalog.fetch_prices.assert_not_awaited()


def test_catalog_failure_is_reported():
    budget = Budget()
    budget.catalog.fetch_prices.side_effect = ApplicationError('places_db_unavailable', 'down', retryable=True)
    turn = ask('q', call(places=[dict(place_name='Eatery')], adults=2), budget=budget)
    assert turn.error == 'CATALOG_UNAVAILABLE' and 'chưa đọc được dữ liệu giá' in turn.reply


def test_tool_is_hidden_without_a_budget_catalog():
    llm = MockLLMAdapter([finish('conversation')])
    chat(workflow(), 'q', llm=llm, place_reader=object(), place_resolver=object())
    assert 'estimate_place_cost' not in {tool['name'] for tool in llm.requests[0].tools}
    assert 'calculation is unavailable' in llm.requests[0].messages[0]['content']
