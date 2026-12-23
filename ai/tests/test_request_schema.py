"""The model owns interpretation and repair; code validates only the declared contract."""
import json
from unittest.mock import AsyncMock

import pytest

from ai.agents.llm import MockLLMAdapter
from ai.orchestration.request_schema import InvalidTripValue, request_guide, validate_model_value
from ai.workflows.request_updates import RequestPatch, apply_changes
from orchestrator_support import change, chat, planning_call
from shared.contracts import TripRequest
from test_destination_resolution import request
from test_graph_workflow import workflow


@pytest.mark.parametrize('path,value', [
    ('preferences.transport_modes', ['xe máy thuê']),
    ('preferences.transport_modes', ['car', 'walking']),
    ('preferences.pace', 'thư thả, không xếp quá dày'),
    ('budget.scope', 'cả hai vợ chồng'),
    ('budget.flexibility', 'tùy tình hình'),
    ('travelers.adults', True),
    ('travelers.children_ages', [18]),
    ('additional_constraints', [dict(type='custom', description='x', is_hard=True)]),
    ('preferences.taxonomy_interests', [dict(text='cafe', service_tags=['coffee'])]),
    ('trip.room_requirement', dict(room_count=2, occupancies=[2])),
])
def test_invalid_changes_reject_entire_patch_without_modifying_inputs(path, value):
    seed = TripRequest.model_validate(request('EXPLICIT'))
    before = seed.model_dump_json()
    patch = RequestPatch(changes=[change('budget.amount', 1), change(path, value)])
    raw_patch = patch.model_dump_json()
    with pytest.raises(InvalidTripValue) as exc:
        apply_changes(seed, patch, model_patch=True)
    assert exc.value.detail['field'] == path
    assert exc.value.detail['issues']
    assert seed.model_dump_json() == before and patch.model_dump_json() == raw_patch


@pytest.mark.parametrize('path,bad,valid', [
    ('preferences.transport_modes', ['xe máy thuê'], ['motorbike']),
    ('preferences.pace', 'thư thả, không xếp quá dày', 'relaxed'),
    ('budget.scope', 'cả hai vợ chồng', 'whole_trip'),
    ('budget.flexibility', 'tùy tình hình', 'flexible'),
])
def test_same_orchestrator_repairs_value_once_before_workflow_execution(path, bad, valid):
    graph = workflow()
    graph.run_turn = AsyncMock(wraps=graph.run_turn)
    seed = TripRequest.model_validate(request('USER_UNKNOWN'))
    original = change(path, bad)
    llm = MockLLMAdapter([
        planning_call(original, action='destination_recommendation'),
        planning_call(change(path, valid), action='destination_recommendation', call_id='repair')])
    result = chat(graph, 'Tư vấn chuyến đi theo yêu cầu của mình', seed=seed, llm=llm)
    assert not result.error and len(llm.requests) == 2
    graph.run_turn.assert_awaited_once()
    feedback = json.loads(llm.requests[1].messages[-1]['output']['validation_error'])
    assert feedback['code'] == 'invalid_trip_value' and feedback['field'] == path
    assert llm.requests[1].messages[-2]['tool_calls'][0]['arguments']['changes'] == [original]
    group, field = path.split('.')
    assert getattr(getattr(result.request, group), field) == valid


def test_exhausted_repair_keeps_state_and_does_not_execute_graph():
    seed = TripRequest.model_validate(request('EXPLICIT'))
    before = seed.model_dump_json()
    graph = workflow()
    graph.run_turn = AsyncMock(wraps=graph.run_turn)
    bad = change('preferences.transport_modes', ['xe máy thuê'])
    llm = MockLLMAdapter([planning_call(bad), planning_call(bad, call_id='repair')])
    result = chat(graph, 'Mình thuê xe máy', seed=seed, llm=llm)
    assert result.error == 'INVALID_ANSWER' and len(llm.requests) == 2
    assert seed.model_dump_json() == before
    graph.run_turn.assert_not_called()


def test_unchanged_legacy_values_survive_resume_without_repair():
    seed = TripRequest.model_validate(request('EXPLICIT'))
    seed.preferences.transport_modes = ['xe máy thuê']
    seed.preferences.pace = 'thư thả, không xếp quá dày'
    seed = TripRequest.model_validate_json(seed.model_dump_json())
    assert apply_changes(seed, RequestPatch(changes=[]), model_patch=True) == seed


def test_shared_guide_preserves_enum_values_formats_and_bounds():
    fields, types = request_guide()
    assert set(fields) == set(TripRequest.model_fields) - {'schema_version', 'meta', 'missing_fields'}
    assert 'whole_trip|per_person|group_per_day|per_person_per_day' in fields['budget']
    assert 'walking|bicycle|motorbike|car|public_transport' in fields['preferences']
    assert 'relaxed|balanced|active' in fields['preferences']
    assert 'type:avoid_region|require_region|avoid_place_type|lodging_requirement|place_feature' in fields['additional_constraints']
    assert 'date|null' in fields['trip'] and '@Clock' in fields['daily_preferences']
    assert 'pattern=' in types['Clock'] and '9223372036854775807' in types['Money']
    assert json.dumps(dict(fields=fields, types=types)).count('nature_scenery') == 1
    with pytest.raises(InvalidTripValue):
        validate_model_value('daily_preferences.0.activity_start', '25:00')
    with pytest.raises(InvalidTripValue):
        validate_model_value('price_limits.0.unit', 'đồng một người')


def test_output_schema_compaction_keeps_validation_and_title_named_fields():
    from ai.agents.llm.openai import strict_schema
    schema = dict(type='object', title='Output', additionalProperties=False, properties={
        'title': dict(type='string', title='Title', minLength=1),
        'mode': dict(type='string', title='Mode', enum=['a', 'b']),
        'count': dict(type='integer', title='Count', minimum=1, maximum=3)})
    compact = strict_schema(schema, omit_titles=True)
    assert compact['properties']['title'] == dict(type='string', minLength=1)
    assert compact['properties']['mode']['enum'] == ['a', 'b']
    assert compact['properties']['count'] == dict(type='integer', minimum=1, maximum=3)
    assert compact['additionalProperties'] is False and set(compact['required']) == set(schema['properties'])
    assert schema['title'] == 'Output'
