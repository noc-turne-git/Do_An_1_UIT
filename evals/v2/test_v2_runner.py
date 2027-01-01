"""Offline integration checks for evidence preservation, accounting and conversation isolation."""
import json
import io
from types import SimpleNamespace
from urllib.error import HTTPError

import pytest

from evals.v2.artifacts import (METRICS, accounted_sequence, export_turn, generate_report, numeric_metrics,
                               read_json, read_review, write_json)
from evals.v2.run import ROOT, prepare, run_batch
from evals.v2 import run as runner


@pytest.fixture
def dataset_path(tmp_path):
    data = read_json(ROOT / 'dataset.json')
    data['scenarios'] = data['scenarios'][:2]
    for scenario in data['scenarios']:
        scenario['turns'] = scenario['turns'][:2]
    path = tmp_path / 'input.json'
    write_json(path, data)
    return path


def test_accounting_includes_retries_and_not_nested_tools_or_cached_tokens():
    raw = dict(finalized=True, duration_ms=240, llm_calls=[
        dict(agent='llm_orchestrator', duration_ms=10, usage={'total_tokens': 15}),
        dict(agent='llm_orchestrator', duration_ms=20, usage={'total_tokens': 25}),
        dict(agent='llm_composer', duration_ms=30, usage={'total_tokens': 35}),
        dict(agent='destination_agent', duration_ms=40, usage={'total_tokens': 45}),
    ], tools=[dict(agent='llm_orchestrator', duration_ms=100),
              dict(agent='destination_agent', duration_ms=80)],
        llm={'tokens': dict(input_tokens=90, output_tokens=30, total_tokens=120)})
    values = numeric_metrics(raw, 999)
    assert values == dict(total_duration_ms=240, orchestrator_duration_ms=30,
        tool_execution_duration_ms=100, composer_duration_ms=30,
        input_tokens=90, output_tokens=30, total_tokens=120,
        orchestrator_tokens=40, composer_tokens=35)
    raw['llm_calls'][0]['usage']['total_tokens'] = None
    assert numeric_metrics(raw)['orchestrator_tokens'] is None
    assert numeric_metrics(None, 999)['total_tokens'] is None
    assert numeric_metrics({'finalized': False}, 999)['orchestrator_duration_ms'] is None
    assert numeric_metrics(dict(finalized=True, llm_calls=[], tools=[]))['composer_tokens'] == 0


def test_trace_export_preserves_native_payloads_and_all_stage_inputs(tmp_path):
    source = tmp_path / 'source' / 'conversation001' / 'runs' / 'run001'
    source.mkdir(parents=True)
    prompt = 'User and model input ' * 200
    digest = 'a' * 64
    write_json(source / 'payloads' / f'{digest}.json', prompt)
    def event(sequence, kind, phase, result=None, **kwargs):
        return dict(sequence=sequence, event_type=kind, phase=phase, result=result,
            conversation_id='conversation-id', run_id='run-id', span_id='agent-span',
            agent='llm_orchestrator', step='agent_runtime.llm', **kwargs)
    events = [
        event(1, 'llm.request', 'prepared', {'request': {'messages': [{'$payload': digest}]}}),
        event(2, 'llm.attempt', 'started', {'agent': 'llm_orchestrator'}),
        event(3, 'llm.response', 'received', {'output': {'reply': 'actual output'}, 'token_usage': {'total_tokens': 12}}),
        event(4, 'response.route', 'completed', {'composer_skipped': True}),
        event(5, 'http.turn', 'completed', {'http_status': 201}),
    ]
    encoded = ''.join(json.dumps(e) + '\n' for e in events)
    (source / 'events.jsonl').write_text(encoded, encoding='utf-8')
    write_json(source / 'metrics.json', dict(finalized=True, run_id='run-id', last_sequence=5,
        duration_ms=50, llm_calls=[dict(agent='llm_orchestrator', sequence=2, response_sequence=3,
            duration_ms=25, usage={'total_tokens': 12})], tools=[],
        llm={'tokens': {'input_tokens': 10, 'output_tokens': 2, 'total_tokens': 12}}))
    folder = tmp_path / 'export'
    folder.mkdir()
    meta = dict(scenario_id='DL-01', turn_id='T1', user_input='actual user message',
                response={'assistant': {'content': 'actual output'}},
                conversation_id='conversation-id', run_id='run-id', client_duration_ms=99)
    values, notes = export_turn(folder, meta, tmp_path / 'source')
    assert not notes
    assert (folder / 'raw/events.jsonl').read_bytes() == (source / 'events.jsonl').read_bytes()
    assert (folder / f'raw/payloads/{digest}.json').read_bytes() == (source / f'payloads/{digest}.json').read_bytes()
    expanded = read_json(folder / 'stages.json')
    assert expanded['llm_calls'][0]['input']['messages'] == [prompt]
    assert expanded['llm_calls'][0]['output']['output']['reply'] == 'actual output'
    assert [s['sequence'] for s in expanded['stages']] == [1, 2, 3, 4, 5]
    assert prompt in (folder / 'trace.md').read_text(encoding='utf-8')
    assert values['total_duration_ms'] == 50 and values['composer_tokens'] == 0
    # The logger closes the outer user_turn span after metrics.json is finalized at http.turn.
    closing = dict(event(6, 'span', 'completed'), step='user_turn')
    (source / 'events.jsonl').write_text(encoded + json.dumps(closing) + '\n', encoding='utf-8')
    values, notes = export_turn(folder, meta, tmp_path / 'source')
    assert not notes
    assert values['total_duration_ms'] == 50 and values['orchestrator_tokens'] == 12
    # An unfinished HTTP trace cannot make absent calls look like measured zero.
    (source / 'events.jsonl').write_text(''.join(json.dumps(e) + '\n' for e in events[:-1]), encoding='utf-8')
    values, notes = export_turn(folder, meta, tmp_path / 'source')
    assert notes and values['total_duration_ms'] == 99
    assert values['composer_tokens'] is None


def test_only_the_closing_user_turn_span_may_follow_finalized_metrics():
    http = dict(sequence=5, event_type='http.turn', phase='completed', step='http.turn')
    span = dict(sequence=6, event_type='span', phase='completed', step='user_turn')
    late_call = dict(sequence=6, event_type='llm.response', phase='received', step='agent_runtime.llm')
    assert accounted_sequence([http]) == accounted_sequence([http, span]) == 5
    assert accounted_sequence([http, late_call]) is None
    assert accounted_sequence([dict(http, phase='started'), span]) is None
    assert accounted_sequence([]) is None


class FakeAPI:
    def __init__(self, fail_second=False, app_error_first=False):
        self.posts = []
        self.conversations = {}
        self.fail_second = fail_second
        self.app_error_first = app_error_first

    def request(self, method, path, body=None):
        result = dict(status=200, body={}, run_id=None, duration_ms=10)
        if method == 'POST' and path.endswith('/conversations'):
            identifier = f'chat-{len(self.conversations) + 1}'
            self.conversations[identifier] = []
            result.update(status=201, body={'conversation_id': identifier})
        elif method == 'GET':
            conversation_id = path.rsplit('/', 1)[-1]
            history = self.conversations[conversation_id]
            result['body'] = dict(turn_context={'expected_revision': len(history),
                'question_id': 'server-question' if history else None,
                'expected_input_revision': 7 if history else None}, history=history.copy())
        else:
            history = self.conversations[body['conversation_id']]
            assert body['expected_revision'] == len(history)
            assert body['question_id'] == ('server-question' if history else None)
            assert 'orchestrator_expected' not in body and 'agent_output_expected' not in body
            self.posts.append(body.copy())
            if self.fail_second and body['conversation_id'] == 'chat-1' and len(history) == 1:
                result.update(status=409, body={'error': 'stale_turn'})
            else:
                history.append(body['content'])
                result['body'] = {'assistant': {'content': f'Actual reply {len(history)}'}}
                if self.app_error_first and len(history) == 1:
                    result['body']['error_code'] = 'LLM_TIMEOUT'
        return result


def test_runner_preserves_server_context_and_actual_history_between_turns(tmp_path, dataset_path):
    root = tmp_path / 'eval'
    _, dataset = prepare(root, 'batch', dataset_path)
    api = FakeAPI(app_error_first=True)
    run_batch(root, 'batch', api, tmp_path / 'missing-source')
    assert len(api.posts) == 4
    assert len({p['input_id'] for p in api.posts}) == 4
    assert [p['content'] for p in api.posts] == [t['user'] for s in dataset['scenarios'] for t in s['turns']]
    report = read_json(root / 'reports/batch/report.json')
    assert report['dataset']['executed_turns'] == 4
    assert report['status'] == 'completed_with_errors'
    assert report['turns'][0]['status'] == 'failed'
    assert report['turns'][1]['status'] == 'completed'
    assert report['dataset']['metrics']['total_tokens']['value'] is None
    assert report['dataset']['metrics']['total_duration_ms']['value'] == 20
    assert len(report['dataset']['metrics']) == len(METRICS) == 16
    for name in ('report.md', 'report.csv', 'report.json'):
        assert (root / 'reports/batch' / name).exists()
    assert (root / 'report.md').exists()
    first = dataset['scenarios'][0]
    context = read_json(root / 'trace' / first['slug'] / 'batch/turn_02/context_before.json')
    assert context['history'] == [first['turns'][0]['user']]
    with pytest.raises(FileExistsError):
        prepare(root, 'batch', dataset_path)


def test_http_failure_stops_only_affected_scenario_and_report_keeps_failed_turn(tmp_path, dataset_path):
    root = tmp_path / 'eval'
    prepare(root, 'failure', dataset_path)
    run_batch(root, 'failure', FakeAPI(fail_second=True), tmp_path / 'missing')
    report = read_json(root / 'reports/failure/report.json')
    assert report['status'] == 'failed'
    assert report['turns'][1]['status'] == 'failed'
    assert report['turns'][2]['status'] == 'completed'


def test_reviews_aggregate_check_counts_without_changing_outputs(tmp_path, dataset_path):
    root = tmp_path / 'eval'
    _, dataset = prepare(root, 'review', dataset_path)
    run_batch(root, 'review', FakeAPI(), tmp_path / 'missing')
    scenario = dataset['scenarios'][0]
    before = []
    for index, (passed, total) in enumerate(((1, 2), (9, 10)), 1):
        folder = root / 'trace' / scenario['slug'] / 'review' / f'turn_{index:02d}'
        before.append((folder / 'response.json').read_bytes())
        review = read_json(folder / 'review.json')
        review['reviewer'] = 'offline-reviewer'
        review['metrics']['required_content_pass_rate'].update(applicable=True, passed=passed, total=total,
            reason='Checked each expected item', evidence=['response.json:assistant.content'])
        review['metrics']['clarification_correct'].update(applicable=True, value=index == 1,
            reason='Checked expected missing fields against actual history', evidence=['context_before.json'])
        write_json(folder / 'review.json', review)
    report = generate_report(root, 'review')
    value = report['scenarios'][0]['metrics']['required_content_pass_rate']
    assert value['value'] == 10 / 12  # Weighted check counts, not the mean of the two pass rates.
    assert value['numerator'] == 10 and value['denominator'] == 12
    assert report['scenarios'][0]['metrics']['clarification_correct']['value'] == .5
    for index in (1, 2):
        folder = root / 'trace' / scenario['slug'] / 'review' / f'turn_{index:02d}'
        assert (folder / 'response.json').read_bytes() == before[index - 1]
    review_path = root / 'trace' / scenario['slug'] / 'review/turn_01/review.json'
    review = read_json(review_path)
    review['metrics']['required_content_pass_rate']['passed'] = 3
    write_json(review_path, review)
    with pytest.raises(ValueError, match='integers'):
        read_review(review_path)


def test_prepare_reports_unrun_not_zero_and_retains_all_scenarios(tmp_path, dataset_path):
    root = tmp_path / 'eval'
    prepare(root, 'preview', dataset_path, selected=['DL-01'])
    report = read_json(root / 'reports/preview/report.json')
    assert len(report['scenarios']) == 2
    assert report['dataset']['planned_turns'] == 4
    assert report['dataset']['executed_turns'] == 0
    assert all(value['value'] is None for value in report['dataset']['metrics'].values())
    assert report['scenarios'][0]['metrics']['total_tokens']['missing'] == 2
    with pytest.raises(ValueError):
        prepare(root, '../escape', dataset_path)


def test_demo_auth_uses_requested_account_without_logging_secrets(monkeypatch, capsys):
    requests = []
    def open_request(request, timeout):
        requests.append((request, timeout))
        return io.BytesIO(json.dumps({'access_token': 'fake-demo-access-token',
            'refresh_token': 'fake-demo-refresh-token', 'user': {'email': runner.DEMO_EMAIL}}).encode())
    monkeypatch.setattr(runner, 'build_opener', lambda *handlers: SimpleNamespace(open=open_request))
    config = SimpleNamespace(supabase_url='https://auth.example.test',
                             supabase_publishable_key=runner.SecretStr('fake-public-key'))
    token = runner.demo_access_token(settings=config)
    request, timeout = requests[0]
    assert token == 'fake-demo-access-token'
    assert request.full_url == 'https://auth.example.test/auth/v1/token?grant_type=password'
    assert json.loads(request.data) == {'email': 'demo@example.com', 'password': '123456'}
    assert timeout == 30
    assert capsys.readouterr() == ('', '')


@pytest.mark.parametrize('failure', ['http_error', 'wrong_account', 'invalid_json', 'invalid_email_type'])
def test_demo_auth_fails_without_guest_fallback_or_secret_error_text(monkeypatch, failure):
    attempted = []
    def open_request(request, timeout):
        attempted.append(request.full_url)
        if failure == 'http_error':
            raise HTTPError(request.full_url, 400, 'private-auth-error-body', {},
                            io.BytesIO(b'private-auth-error-body'))
        if failure == 'invalid_json':
            return io.BytesIO(b'private-auth-error-body')
        email = 'another@example.test' if failure == 'wrong_account' else 42
        return io.BytesIO(json.dumps({'access_token': 'private-access-token',
                                     'user': {'email': email}}).encode())
    monkeypatch.setattr(runner, 'build_opener', lambda *handlers: SimpleNamespace(open=open_request))
    config = SimpleNamespace(supabase_url='https://auth.example.test',
                             supabase_publishable_key=runner.SecretStr('private-config-key'))
    with pytest.raises(ValueError) as error:
        runner.demo_access_token(settings=config)
    assert len(attempted) == 1
    assert '/auth/v1/token?' in attempted[0]
    for secret in ('private-auth-error-body', 'private-access-token', 'private-config-key'):
        assert secret not in str(error.value)


def test_demo_auth_is_deferred_in_offline_modes_and_is_default_for_future_runs(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(runner, 'ROOT', tmp_path)
    monkeypatch.setenv('EVAL_ACCESS_TOKEN', 'unrelated-account-token')
    monkeypatch.setattr(runner, 'demo_access_token', lambda **kwargs: calls.append('demo-login') or 'demo-token')
    def make_api(base_url, **kwargs):
        calls.append(('api', base_url, kwargs))
        return SimpleNamespace()
    monkeypatch.setattr(runner, 'ChatAPI', make_api)
    monkeypatch.setattr(runner, 'prepare', lambda *args: calls.append('prepare'))
    monkeypatch.setattr(runner, 'generate_report', lambda *args: calls.append('report'))
    monkeypatch.setattr(runner, 'run_batch', lambda *args: calls.append(('run', args[2].auth_email)))
    runner.main(['--prepare', '--batch', 'offline'])
    assert calls == ['prepare']
    calls.clear()
    runner.main(['--report', 'offline'])
    assert calls == ['report']
    calls.clear()
    runner.main(['--batch', 'future-run'])
    assert calls == ['demo-login', ('api', 'http://127.0.0.1:8001',
        {'token': 'demo-token', 'anonymous': False, 'timeout': 600}),
        'prepare', ('run', 'demo@example.com')]
