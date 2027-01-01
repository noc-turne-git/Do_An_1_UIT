"""A reply that carries the schedule card never receives the daily rows a second time. Offline."""
import json

import pytest

from ai.agents.llm import MockLLMAdapter
from orchestrator_support import chat, change, finish, planning_call
from shared.contracts import Finding, TripRequest
from shared.planning_endpoints import CABLE_CAR_NOTE
from test_analyze_itinerary import call as analysis_call
from test_destination_resolution import request
from test_graph_workflow import workflow

EXPLICIT = TripRequest.model_validate(request('EXPLICIT'))


def composer():
    return MockLLMAdapter([dict(kind='final', output=dict(text='Lịch đã sẵn sàng.'))])


def sent(llm):
    return llm.requests[0].messages[-1]['content']


def planned(graph, **kwargs):
    return chat(graph, 'Lập lịch', planning_call(), finish(), seed=EXPLICIT, **kwargs)


def with_cable_car(run):
    """The stored validation carries one identical note per stop behind the cable car."""
    run.outputs['validator'].warnings = [
        Finding(type='travel_time_warning', rule='travel_time', severity='soft', message=CABLE_CAR_NOTE, place_id=key)
        for key in ('ba-na', 'golden-bridge')]
    return run


def test_a_new_itinerary_reaches_the_orchestrator_in_full_and_the_composer_without_daily_rows():
    llm, writer = MockLLMAdapter([planning_call(), finish()]), composer()
    turn = chat(workflow(), 'Lập lịch', llm=llm, composer=writer, seed=EXPLICIT)
    days = {str(day.date) for day in turn.run.final_result.days}
    full = llm.requests[1].messages[-1]['output']['facts']
    data = sent(writer)
    assert turn.itinerary_card and data['itinerary_card'] is True
    assert days and days <= full.keys()
    assert data['facts'] == {key: value for key, value in full.items() if key not in days}
    assert data['facts']['validation'] == 'accepted' and 'summary' in data['facts']
    first = turn.run.final_result.days[0].activities[0]
    assert f'{first.start_time}–{first.departure_time}' not in json.dumps(data, ensure_ascii=False)
    assert turn.reply == 'Lịch đã sẵn sàng.'


def test_reading_the_saved_itinerary_shows_its_card_and_keeps_the_cable_car_note():
    graph = workflow()
    previous = with_cable_car(planned(graph).run)
    writer = composer()
    turn = chat(graph, 'Cho mình xem lại lịch ngày 1', planning_call(action='read_result'), finish(),
                previous=previous, composer=writer)
    assert turn.tool_status == 'COMPLETED' and turn.itinerary_card
    data = sent(writer)
    assert not {str(day.date) for day in previous.final_result.days} & data['facts'].keys()
    assert data['warnings'] == [CABLE_CAR_NOTE]


def test_undated_daily_rows_are_removed_too():
    graph = workflow()
    previous = planned(graph).run
    for itinerary in (previous.final_result, previous.outputs['planning_engine']):
        for day in itinerary.days:
            day.date = None
    writer = composer()
    chat(graph, 'Xem lại', planning_call(action='read_result'), finish(), previous=previous, composer=writer)
    assert not [key for key in sent(writer)['facts'] if key.startswith('Ngày ')]


def test_an_analysis_after_reading_the_schedule_still_shows_the_card():
    graph = workflow()
    previous = planned(graph).run
    turn = chat(graph, 'Xem lại lịch, ngày 1 có dày không?', planning_call(action='read_result'),
                analysis_call('density', day=1), previous=previous, composer=composer())
    assert turn.itinerary_card and turn.reply == 'Lịch đã sẵn sàng.'


@pytest.mark.parametrize('script', [
    [finish('information')],
    [analysis_call('density', day=1)],
])
def test_other_turns_that_reuse_the_itinerary_have_no_card(script):
    graph = workflow()
    previous = planned(graph).run
    assert not chat(graph, 'Ngày 1 có dày không?', *script, previous=previous, composer=composer()).itinerary_card


def test_a_schedule_that_fails_verification_has_no_card():
    graph = workflow()
    previous = planned(graph).run
    previous.outputs['validator'].is_valid = False
    turn = chat(graph, 'Xem lại', planning_call(action='read_result'), previous=previous)
    assert turn.error == 'UNVERIFIED_RESULT' and not turn.itinerary_card


def test_an_open_question_has_no_card():
    turn = chat(workflow(), 'Lập lịch', planning_call(change('trip.duration_days', 3)))
    assert turn.tool_status == 'NEEDS_INPUT' and not turn.itinerary_card
