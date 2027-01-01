"""Stops whose visit already includes the cable car ride say so. Other access points keep the old note."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from ai.planning.itinerary_analysis import analyze
from ai.workflows.planning.planning_response import render_itinerary
from scripts.apply_catalog_quality import plan
from shared.contracts import Itinerary, PlanningInput, RoadAccess, VisitDuration
from shared.planning_endpoints import CABLE_CAR_NOTE
from test_analyze_itinerary import stored  # noqa: F401

ROOT = Path(__file__).resolve().parents[2]
CABLE_CAR_PLACES = {'curated-nha_trang-be36e430c0b9', 'curated-da_nang-a29ad7176213', 'curated-da_nang-8892ac137329'}
BOAT_LINE = 'Lịch chỉ tính đường bộ đến điểm tiếp cận, chưa bao gồm hành trình đi tàu.'
STATION = dict(latitude=16.0, longitude=108.0, label='Ga cáp treo Suối Mơ', visit_includes_cable_car=True)
PIER = dict(latitude=12.2, longitude=109.2, label='Bến tàu')
CASES = [({'museum': STATION}, True, False), ({'museum': PIER}, False, True),
         ({'museum': STATION, 'diner': PIER}, True, True)]


def test_note_wording():
    assert CABLE_CAR_NOTE == ('Đường bộ đến ga cáp treo. Thời gian tham quan đã gồm cáp treo hai chiều, '
                              'chưa gồm thời gian xếp hàng.')


def test_only_the_three_reviewed_places_carry_the_flag_into_the_catalog():
    access = json.loads((ROOT / 'data/road_access.json').read_text(encoding='utf-8'))
    assert {key for key, entry in access.items() if entry.get('visit_includes_cable_car')} == CABLE_CAR_PLACES
    columns = ('name', 'area_id', 'primary_taxonomy', 'price', 'routing_latitude', 'routing_longitude',
               'routing_label', 'visit_duration')
    changes, _ = plan('routing', {key: dict.fromkeys(columns) | {'place_id': key} for key in access}, {'locations': []})
    stored_flags = {key for key, value in changes.items() if 'visit_duration' in value
                    and VisitDuration.model_validate(value['visit_duration']).includes_cable_car}
    assert stored_flags == CABLE_CAR_PLACES


def test_saved_data_without_the_flag_still_loads_and_keeps_its_payload():
    assert RoadAccess.model_validate(PIER).visit_includes_cable_car is False
    assert RoadAccess.model_validate(PIER).model_dump() == PIER
    assert RoadAccess.model_validate(STATION).model_dump() == STATION
    saved = dict(min_minutes=60, typical_minutes=60, max_minutes=60, source='catalog')
    assert 'includes_cable_car' not in VisitDuration.model_validate(saved).model_dump()


@pytest.mark.parametrize('access,cable_car,boat', CASES)
def test_analysis_limits(stored, access, cable_car, boat):  # noqa: F811
    itinerary = stored.itinerary.model_copy(update={
        'road_access_points': {key: RoadAccess.model_validate(point) for key, point in access.items()}})
    limits = analyze(type(stored)(**{**stored.__dict__, 'itinerary': itinerary}), ['route'])[-1]
    notes = {note.code: note.message for note in limits}
    assert (notes.get('CABLE_CAR_IN_VISIT') == CABLE_CAR_NOTE) is cable_car
    assert ('FERRY_NOT_INCLUDED' in notes) is boat


@pytest.mark.parametrize('access,cable_car,boat', CASES)
def test_schedule_card_lines(stored, access, cable_car, boat):  # noqa: F811
    itinerary = Itinerary.model_validate(stored.itinerary.model_dump(mode='json') | {'road_access_points': access})
    handoff = SimpleNamespace(
        budget_evaluation=SimpleNamespace(places=[SimpleNamespace(place_id=key, candidate=SimpleNamespace(name=name))
                                                  for key, name in stored.names.items()]),
        request=SimpleNamespace(trip=SimpleNamespace(timing_note=None), must_do=[], destination=SimpleNamespace(must_visit=[]),
                                preferences=SimpleNamespace(taxonomy_interests=[])))
    planning = SimpleNamespace(optimization=SimpleNamespace(prefer_meals=False))
    lines = render_itinerary(handoff, planning, itinerary).splitlines()
    notes = [line for line in lines if line.startswith((CABLE_CAR_NOTE, BOAT_LINE))]
    if cable_car and boat:
        assert notes == [f'{BOAT_LINE} Áp dụng cho: Quán ăn.', f'{CABLE_CAR_NOTE} Áp dụng cho: Bảo tàng.']
    else:
        assert notes == [CABLE_CAR_NOTE if cable_car else BOAT_LINE]


def test_validator_words_each_stop_by_its_own_access():
    from ai.planning.engine import CPSATPlanningEngine
    from ai.planning.validator import ItineraryValidator
    from ai.workflows.planning.mock_workflow import fixture

    payload = fixture('planning_input')
    ids = [key for key in payload['travel_time_matrix']['locations'] if not key.startswith('__VIRTUAL')]
    payload['road_access_points'] = {key: STATION if i % 2 else PIER for i, key in enumerate(ids)}
    planning = PlanningInput.model_validate(payload)
    itinerary = CPSATPlanningEngine().solve(planning).itinerary
    result = ItineraryValidator().check(itinerary, planning).validation
    assert result.is_valid
    messages = {w.place_id: w.message for w in result.warnings if w.place_id in itinerary.road_access_points}
    assert len(messages) >= 2 and {itinerary.road_access_points[key].visit_includes_cable_car for key in messages} == {True, False}
    for key, message in messages.items():
        point = itinerary.road_access_points[key]
        assert message == (CABLE_CAR_NOTE if point.visit_includes_cable_car else 'Tuyến đường bộ đến Bến tàu. Chưa tính chặng đi tàu.')
