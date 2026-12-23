from datetime import datetime, timezone
from uuid import uuid4

import pytest

from ai.orchestration.response_router import preference_turn
from ai.schemas.travel_preferences import Inventory, ManagementCard, ManagementResult
from shared.travel_preferences import PATHS, NextTrip, project, validate_value, values_at


@pytest.mark.parametrize(('group', 'reply'), [
    ('nextTrip', 'Đây là mục chuyến đi dự kiến của bạn.'),
    (None, 'Đây là sở thích du lịch của bạn.'),
])
def test_profile_list_reply_matches_card_group(group, reply):
    inventory = Inventory(items=[], review_paths=[], legacy_values={}, revision='inventory',
                          path_revisions={}, paths={})
    card = ManagementCard(card_id=uuid4(), revision=1, expires_at=datetime.now(timezone.utc),
                          inventory=inventory, group=group, status='listed')
    result = preference_turn(None, None, None, ManagementResult(status='LISTED', card=card))

    assert result.reply == reply
    assert result.travel_preferences_card == card


@pytest.mark.parametrize('path', [path for path in PATHS if PATHS[path].choices])
def test_choices_round_trip(path):
    spec = PATHS[path]
    group, field = path.split('.')
    for value in spec.choices:
        raw = {field: [value] if spec.multiple else value}
        if value == 'Other':
            raw[spec.other] = 'Ẩm thực Việt'
        expected = {'option': 'Other', 'text': 'Ẩm thực Việt'} if value == 'Other' else value
        assert values_at({group: raw}, path) == ([expected], False)
    with pytest.raises(ValueError):
        validate_value(path, 'unknown')


def test_overlay_empty_and_other_scope():
    raw = {'foodPreferences': {'restaurants': ['Local street food']},
           'personalizationMemories': {'Food': []}, 'places': {'visited': ['Huế']},
           'wrappingUp': {'activities': ['Shopping'], 'notes': 'note'}}
    inventory = {path: (values, review) for path, values, review in project(raw)}
    assert inventory['foodPreferences.restaurants'] == ([], True)
    result = dict((path, values) for path, values, _ in project(raw, retrieval=True))
    assert 'foodPreferences.restaurants' not in result
    assert 'wrappingUp.notes' not in result
    assert result['wrappingUp.activities'] == ['Shopping']
    assert all(not path.startswith('places') for path in inventory)
    assert raw['places'] == {'visited': ['Huế']}


@pytest.mark.parametrize('data', [
    {'hasTrip': True}, {'hasTrip': False, 'destination': 'Huế'},
    {'hasTrip': True, 'destination': 'Huế', 'startDate': '2026-02-31'},
    {'hasTrip': True, 'destination': 'Huế', 'adults': True},
    {'hasTrip': True, 'destination': 'Huế', 'flexibleDays': 2.5},
    {'hasTrip': True, 'destination': 'Huế', 'destinations': ['Hội An']},
    {'hasTrip': True, 'destination': 'Huế', 'flexibleMonths': ['2026-13']},
])
def test_invalid_next_trip(data):
    with pytest.raises(ValueError):
        NextTrip.model_validate(data)


def test_legacy_next_trip_and_damaged_item():
    raw = {'hasTrip': True, 'destination': 'Huế, Hội An', 'adults': 0, 'children': 0}
    assert validate_value('nextTrip', raw) == raw
    assert values_at({'travelStyle': {'splurges': ['Stay', 'Other', 'unknown']}}, 'travelStyle.splurges') == (['Stay'], True)
from ai.workflows.planning.travel_preference_suggestions import suggestions, apply_suggestions
from ai.workflows.request_updates import empty_request
from datetime import date


def test_suggestion_maps_only_supported_and_respects_scope():
    raw = [{'path': 'foodPreferences.restaurants', 'value': 'Local street food', 'id': '1', 'revision': '1'},
           {'path': 'wrappingUp.activities', 'value': 'Shopping', 'id': '2', 'revision': '2'},
           {'path': 'wrappingUp.notes', 'value': 'Shopping', 'id': '3', 'revision': '3'},
           {'path': 'places.visited', 'value': 'Huế', 'id': '4', 'revision': '4'}]
    request = empty_request()
    offered = suggestions(request, raw, supported=lambda *_: True)
    assert {item.mapping for item in offered} == {'local_food', 'shopping_market'}
    result = apply_suggestions(request, [item for item in offered if item.mapping == 'local_food'], current_date=date(2026, 12, 22))
    assert result.preferences.interests == ['Local street food']
    assert result.preferences.taxonomy_interests[0].origin == 'explicit'
    assert not result.preferences.taxonomy_interests[0].is_hard
    assert request.preferences.interests is None
    assert [item.mapping for item in suggestions(result, raw, supported=lambda *_: True)] == ['shopping_market']
    assert not suggestions(request, raw, supported=lambda *_: False)
    assert not suggestions(request, raw, supported=lambda *_: True, dispositions=[item.option_id for item in offered])


@pytest.mark.parametrize('raw', [
    {'hasTrip': False}, {'hasTrip': True, 'destination': 'Huế', 'startDate': '2026-12-21'},
    {'hasTrip': True, 'destination': 'Huế', 'dateMode': 'flexible', 'flexibleMonths': ['2026-11']},
])
def test_next_trip_ineligible(raw):
    from ai.workflows.destination.next_trip import fresh_preview
    assert fresh_preview(raw, date(2026, 12, 22)) is None


def test_next_trip_flexible_months_and_default_party():
    from ai.workflows.destination.next_trip import fresh_preview
    raw = {'hasTrip': True, 'destination': 'Huế', 'adults': 0, 'children': 0, 'dateMode': 'flexible',
           'flexibleMonths': ['2026-11', '2027-01'], 'flexibleDays': 3}
    preview = fresh_preview(raw, date(2026, 12, 22))
    assert preview['months'] == ['2027-01']
    assert preview['adults'] is None and preview['children'] is None
    assert preview['duration_days'] == 3 and preview['start_date'] is None


def test_no_offer_preserves_all_business_stage_inputs(monkeypatch):
    import asyncio
    from copy import deepcopy
    from uuid import uuid4
    from ai.workflows.planning import graph_workflow as module
    from ai.workflows.planning.mock_workflow import fixture, mock_components
    from shared.contracts import TripRequest
    from support import confirmed_trip_request
    from ai.workflows.planning.travel_preference_suggestions import suggestions

    request = TripRequest.model_validate(confirmed_trip_request())
    trip_id, request_id = uuid4(), uuid4()
    original = module.log_execution
    captured = []
    def trace(*args, **kwargs):
        if kwargs.get('event_type') == 'workflow.stage_input':
            captured.append(deepcopy(kwargs['input']['arguments']))
        return original(*args, **kwargs)
    monkeypatch.setattr(module, 'log_execution', trace)
    runs = []
    stage_inputs = []
    evaluated = []
    for enabled in (False, True):
        graph = module.LangGraphOrchestrator(mock_components(), defaults=fixture('planner_defaults'))
        if enabled:
            profile = [{'path': 'foodPreferences.restaurants', 'value': 'Local street food', 'id': 'source', 'revision': 'revision'}]
            def no_offer(run, trip_request):
                evaluated.append(trip_request)
                assert not suggestions(trip_request, profile, supported=lambda *_: False)
                return None
            graph.preference_offer = no_offer
        captured.clear()
        result = asyncio.run(graph.run_turn(request, current_date=date(2026, 11, 4), trip_id=trip_id,
            request_id=request_id, from_chat=True, answer_raw='Plan my trip'))
        assert result.run.state.status == 'completed', result.run.errors
        runs.append(result.run)
        stage_inputs.append(deepcopy(captured))
    assert evaluated
    assert stage_inputs[0] == stage_inputs[1]
    assert runs[0].final_result == runs[1].final_result


@pytest.mark.parametrize('path,value,scope,mapping', [
    ('foodPreferences.restaurants', 'Coffee shops', 'food', 'cafe'),
    ('foodPreferences.restaurants', {'option': 'Other', 'text': 'street food'}, 'food', 'local_food'),
    ('wrappingUp.activities', {'option': 'Other', 'text': 'bãi biển'}, 'activity', 'beach'),
    ('wrappingUp.activities', {'option': 'Other', 'text': 'bảo tàng'}, 'activity', 'museum'),
    ('accommodation.styles', 'Budget-friendly hotels', 'lodging', 'Budget-friendly hotels'),
    ('accommodation.styles', 'Resorts', 'lodging', 'Resorts'),
])
def test_supported_mapping_targets(path, value, scope, mapping):
    from ai.workflows.planning.travel_preference_suggestions import mapping_for
    assert mapping_for(path, value)[:2] == (scope, mapping)


def test_other_does_not_map_a_broad_or_partial_match():
    from ai.workflows.planning.travel_preference_suggestions import mapping_for
    assert mapping_for('wrappingUp.activities', {'option': 'Other', 'text': 'not beach'}) is None
    assert mapping_for('foodPreferences.dietaryRestrictions', 'Vegan') is None
    assert mapping_for('travelStyle.companions', 'Solo') is None
    assert mapping_for('travelStyle.budget', '$ On a budget') is None


def test_existing_scope_kept_when_applying_another_scope():
    from ai.workflows.request_updates import Change, RequestPatch, apply_changes
    before = apply_changes(empty_request(), RequestPatch(changes=[Change(path='preferences.interests', value_json='["museum"]', decision='SPECIFIED')]))
    rows = [{'path': 'foodPreferences.restaurants', 'value': 'Coffee shops', 'id': 'a', 'revision': 'r'}]
    offered = suggestions(before, rows, supported=lambda *_: True)
    updated = apply_suggestions(before, offered, current_date=date(2026, 12, 22))
    assert updated.preferences.interests == ['museum', 'Coffee shops']
    assert updated.preferences.taxonomy_interests[0].text == 'museum'
    assert updated.preferences.taxonomy_interests[1].service_tags == ['cafe']


@pytest.mark.parametrize('interests,decision', [(['Coffee shops'], 'SPECIFIED'), (['street food'], 'SPECIFIED'),
                                               ([], 'SPECIFIED'), (None, 'DECLINED'), (['unmapped custom interest'], 'SPECIFIED')])
def test_existing_or_declined_interest_blocks_food_suggestion(interests, decision):
    from ai.workflows.request_updates import Change, RequestPatch, apply_changes
    import json
    request = apply_changes(empty_request(), RequestPatch(changes=[Change(path='preferences.interests',
        value_json=json.dumps(interests), decision=decision)]))
    profile = [{'path': 'foodPreferences.restaurants', 'value': 'Coffee shops', 'id': 'a', 'revision': 'r'}]
    assert not suggestions(request, profile, supported=lambda *_: True)
