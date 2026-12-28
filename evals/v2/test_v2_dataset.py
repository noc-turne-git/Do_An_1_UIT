"""Approved fixture shape and itinerary-evidence accounting without API/model calls."""
from copy import deepcopy
import hashlib
from pathlib import Path

import pytest

from evals.v2.artifacts import METRICS, generate_report, read_json, write_json
from evals.v2.run import ROOT, accepted_itinerary_id, operation_evidence, prepare, validate_dataset


def dataset():
    return read_json(ROOT / 'dataset.json')


def test_approved_shape_and_v1_preserved():
    data = dataset()
    validate_dataset(data)
    assert data['dataset_id'] == 'travel_chat_eval_v2' and data['version'] == 1
    assert len(data['scenarios']) == 11
    assert [len(s['turns']) for s in data['scenarios']] == [5, 4, 5, 5, 5, 5, 5, 4, 5, 6, 6]
    assert sum(len(s['turns']) for s in data['scenarios']) == 55
    assert len(METRICS) == 16
    source = ROOT.parent / 'v1/dataset.json'
    assert hashlib.sha256(source.read_bytes()).hexdigest() == data['provenance']['base_sha256']
    assert data['metrics'] == read_json(source)['metrics']
    assert sum(s['scope'] == ['Đà Lạt'] for s in data['scenarios']) == 3
    assert sum(any(t.get('planning_intent') in {'create', 'resume'} for t in s['turns'])
               for s in data['scenarios']) == 8


def test_planning_rubric_and_dependency_coverage_are_explicit():
    data = dataset()
    for scenario in data['scenarios']:
        for turn in scenario['turns']:
            output = turn['agent_output_expected']
            if turn.get('planning_intent') in {'create', 'modify', 'resume'}:
                assert len(output['judge_checks']) == 5
                assert output['itinerary_judge_rubric']['id'] == 'accepted_itinerary_quality_v1'
                assert any('accepted itinerary mới' in check for check in output['required_content'])
            if turn['requires_accepted_itinerary']:
                assert output['dependency_coverage_note']
    dalat = data['scenarios'][2]
    assert dalat['turns'][0]['planning_intent'] == 'create'
    assert dalat['turns'][0]['orchestrator_expected']['tool_paths'][0][0]['tool'] == 'plan_trip'
    assert 'Giờ mở cửa Crazy House mới nhất' not in data['scenarios'][1]['turns'][0]['user']
    assert 'Ga Đà Lạt' in data['scenarios'][1]['turns'][0]['user']
    assert 'tăng giá lên tí' in data['scenarios'][0]['turns'][3]['user']
    assert '80 nghìn' not in data['scenarios'][0]['turns'][3]['user']
    assert '80 nghìn' in data['scenarios'][0]['turns'][4]['user']


@pytest.mark.parametrize('body', [None, {}, {'planning_outcome': 'completed'},
    {'itinerary_id': 'old', 'planning_outcome': 'blocked'},
    {'itinerary_id': 'old', 'workflow_status': 'completed', 'error_code': 'FAILED'},
    {'itinerary_id': 123, 'planning_outcome': 'completed'}])
def test_no_false_completion_observation(body):
    assert accepted_itinerary_id(body) is None


def test_old_artifact_and_no_itinerary_do_not_count_as_new_success():
    turn = {'requires_accepted_itinerary': True, 'planning_intent': 'modify'}
    old = operation_evidence(turn, 'old', {'planning_outcome': 'completed', 'itinerary_id': 'old'})
    assert old['prerequisite_observation'] == 'observed'
    assert old['new_itinerary_observation'] == 'not_observed'
    new = operation_evidence(turn, 'old', {'planning_outcome': 'completed', 'itinerary_id': 'new'})
    assert new['new_itinerary_observation'] == 'observed'
    missing = operation_evidence({'requires_accepted_itinerary': True}, None, {'error_code': 'NO_ITINERARY'})
    assert missing['prerequisite_observation'] == 'not_observed'
    assert missing['grading'] == 'offline_review_required'


def test_report_preserves_missing_prerequisite_without_auto_grading(tmp_path):
    root = tmp_path / 'v2'
    _, data = prepare(root, 'preview', ROOT / 'dataset.json')
    turn = data['scenarios'][2]['turns'][1]
    folder = root / 'trace' / data['scenarios'][2]['slug'] / 'preview/turn_02'
    response = {'error_code': 'NO_ITINERARY'}
    write_json(folder / 'response.json', response)
    write_json(folder / 'turn.json', dict(status='completed', operation_evidence=operation_evidence(turn, None, response)))
    report = generate_report(root, 'preview')
    row = next(r for r in report['turns'] if r['scenario_id'] == 'DL-03' and r['turn_id'] == 'T2')
    assert row['operation_evidence']['prerequisite_observation'] == 'not_observed'
    assert all(q['value'] is None for q in row['quality'].values())
    assert report['dataset']['planned_turns'] == 55
    assert len(report['dataset']['metrics']) == 16
    assert report['dataset']['operation_evidence']['new_itinerary_observed'] == 0
    assert report['dataset']['operation_evidence']['prior_itinerary_observed'] == 0
    assert read_json(folder / 'response.json') == response
    assert (root / 'report.md').read_text(encoding='utf-8').startswith('# Eval v2 report')


def test_schema_rejects_bad_prerequisite_type():
    data = deepcopy(dataset())
    data['scenarios'][0]['turns'][0]['requires_accepted_itinerary'] = 'yes'
    with pytest.raises(ValueError, match='boolean'):
        validate_dataset(data)
