"""Verify accounting from real runtime events, including retries and missing usage."""
import asyncio
import json

from ai import logging as traces
from ai.agents.llm import MockLLMAdapter, TransientLLMError
from ai.agents.runtime.harness import AgentHarness
from ai.agents.contracts import AgentContext, AgentDefinition
from ai.orchestration.orchestrator_contracts import FinishDecision
from ai.trace_view import resolve


def test_usage_counts_each_response_once_and_preserves_missing_details(tmp_path, monkeypatch):
    monkeypatch.setitem(traces._settings, 'trace_root', tmp_path)
    monkeypatch.setattr(traces, 'testing_process', lambda: False)
    usage = dict(input_tokens=100, output_tokens=20, total_tokens=120,
                 input_tokens_details={'cached_tokens': 30}, output_tokens_details={'reasoning_tokens': 5})
    with traces.runtime_trace(enabled=True), traces.diagnostic_scope(conversation_id='new', run_id='r'):
        def event(kind, phase, data, **kwargs):
            traces.log_execution(step='llm', event_type=kind, phase=phase, result=data, **kwargs)
        event('llm.attempt', 'started', dict(agent='llm_orchestrator', retry=0, model='test'))
        event('llm.response', 'failed', {}, error='timeout')
        event('llm.attempt', 'started', dict(agent='llm_orchestrator', retry=1, model='test'))
        with traces.diagnostic_scope(agent='llm_orchestrator'):
            event('llm.provider_raw_response', 'received', {'response': {'usage': usage}})
        event('llm.response', 'received', dict(agent='llm_orchestrator', token_usage=usage, duration_ms=25))
        event('http.turn', 'completed', dict(http_status=201))
    path = traces.trace_paths(root=tmp_path, conversation_id='new')[0]
    metrics = json.loads((path.parent / 'metrics.json').read_text(encoding='utf-8'))
    assert metrics['llm']['calls'] == 2 and metrics['llm']['retries'] == 1
    assert metrics['llm']['known_tokens']['total_tokens'] == 120
    assert metrics['llm']['tokens']['total_tokens'] is None  # First call has no usage.
    assert metrics['llm_calls'][1]['usage']['cached_input_tokens'] == 30
    assert metrics['llm_calls'][1]['usage']['reasoning_tokens'] == 5
    assert metrics['llm_calls'][1]['duration_ms'] == 25
    assert metrics['duration_ms'] >= 0 and metrics['finalized']
    summary = (path.parent / 'summary.md').read_text(encoding='utf-8')
    assert 'Turn metrics' in summary and 'llm_orchestrator' in summary


def test_real_harness_records_retry_durations_usage_and_keeps_raw_payloads(tmp_path, monkeypatch):
    monkeypatch.setitem(traces._settings, 'trace_root', tmp_path)
    monkeypatch.setattr(traces, 'testing_process', lambda: False)
    old = tmp_path / 'old' / 'runs' / 'old' / 'events.jsonl'
    old.parent.mkdir(parents=True)
    old.write_bytes(b'{"legacy": true}\n')
    llm = MockLLMAdapter([TransientLLMError('retry'), dict(kind='final',
        output=dict(kind='information', response_instruction='x' * 500, reply='OK'),
        token_usage=dict(input_tokens=10, output_tokens=2, total_tokens=12))])
    definition = AgentDefinition(name='llm_orchestrator', description='test', system_prompt='test',
        output_schema=FinishDecision, limits=dict(max_retries=1, retry_backoff=0))
    with traces.runtime_trace(enabled=True), traces.diagnostic_scope(conversation_id='new', run_id='r'):
        result = asyncio.run(AgentHarness(llm).run(definition, AgentContext(request_id='req', input_data={})))
        traces.log_execution(step='http.turn', event_type='http.turn', phase='completed', result={'http_status': 201})
    assert result.output.kind == 'information'
    path = traces.trace_paths(root=tmp_path, conversation_id='new')[0]
    metrics = json.loads((path.parent / 'metrics.json').read_text(encoding='utf-8'))
    assert metrics['llm']['calls'] == 2
    assert [c['status'] for c in metrics['llm_calls']] == ['failed', 'completed']
    assert all(c['duration_ms'] >= 0 for c in metrics['llm_calls'])
    assert any(s['component'] == 'llm.retry_wait' for s in metrics['spans'])
    events = [resolve(json.loads(line), path.parent) for line in path.read_text(encoding='utf-8').splitlines()]
    assert [e['sequence'] for e in events] == list(range(1, len(events) + 1))
    response = next(e for e in events if e['event_type'] == 'llm.response' and e['phase'] == 'received')
    assert response['result']['output']['response_instruction'] == 'x' * 500
    assert old.read_bytes() == b'{"legacy": true}\n'


def test_failed_provider_after_timeout_is_visible_even_with_http_201(tmp_path, monkeypatch):
    from test_openai_infrastructure import FakeClient, response, setup
    monkeypatch.setitem(traces._settings, 'trace_root', tmp_path)
    monkeypatch.setattr(traces, 'testing_process', lambda: False)
    client = FakeClient([TimeoutError(), response([], 'failed')])
    definition, harness, _ = setup(client, max_retries=1, retry_backoff=0)
    with traces.runtime_trace(enabled=True), traces.diagnostic_scope(conversation_id='failed', run_id='r'):
        result = asyncio.run(harness.run(definition, AgentContext(request_id='req', input_data={})))
        traces.log_execution(event_type='run_turn', phase='completed', result={'error': result.error.code})
        traces.log_execution(event_type='chat.turn', phase='response_staged',
                             result={'error_code': result.error.code, 'workflow_status': 'clarifying'})
        traces.log_execution(event_type='http.turn', phase='completed', result={'http_status': 201})
    path = traces.trace_paths(root=tmp_path, conversation_id='failed')[0]
    metrics = json.loads((path.parent / 'metrics.json').read_text(encoding='utf-8'))
    assert metrics['http_status'] == 201 and metrics['status'] == 'failed'
    assert metrics['error'] == 'LLM_RESPONSE_FAILED' and metrics['llm']['retries'] == 1
    assert 'LLM_RESPONSE_FAILED' in (path.parent / 'summary.md').read_text(encoding='utf-8')
    events = [resolve(json.loads(line), path.parent) for line in path.read_text(encoding='utf-8').splitlines()]
    failure = next(e for e in events if e['step'] == 'agent_runtime.provider_error')
    assert failure['result'] == {'status': 'failed', 'provider_response_id': 'resp_test'}


def test_missing_usage_is_null_and_nested_durations_are_not_added(tmp_path, monkeypatch):
    monkeypatch.setitem(traces._settings, 'trace_root', tmp_path)
    monkeypatch.setattr(traces, 'testing_process', lambda: False)
    with traces.runtime_trace(enabled=True), traces.diagnostic_scope(conversation_id='new', run_id='r'):
        traces.log_execution(event_type='llm.attempt', phase='started', result={'agent': 'a'})
        traces.log_execution(event_type='llm.response', phase='received',
                             result={'agent': 'a', 'duration_ms': 5, 'token_usage': {}})
        traces.log_execution(step='parent', event_type='span', phase='completed', duration_ms=10000)
        traces.log_execution(step='child', event_type='span', phase='completed', duration_ms=9000)
        traces.log_execution(event_type='http.turn', phase='completed', result={'http_status': 201})
    path = traces.trace_paths(root=tmp_path, conversation_id='new')[0]
    metrics = json.loads((path.parent / 'metrics.json').read_text(encoding='utf-8'))
    assert all(v is None for v in metrics['llm']['tokens'].values())
    assert metrics['duration_ms'] < 19000
    assert metrics['llm']['calls_with_usage'] == 0


def test_bound_answer_records_tool_but_no_provider_attempt(tmp_path, monkeypatch):
    from orchestrator_support import chat
    from test_graph_workflow import workflow
    from test_question_batches import start_batch

    graph = workflow()
    previous = start_batch(graph)
    q = previous.pending_questions[0]
    monkeypatch.setitem(traces._settings, 'trace_root', tmp_path)
    monkeypatch.setattr(traces, 'testing_process', lambda: False)
    with traces.runtime_trace(enabled=True), traces.diagnostic_scope(conversation_id='bound', run_id='literal'):
        result = chat(graph, '1. chưa biết', previous=previous, question_id=q.question_id,
                      episode_id=q.episode_id, llm=MockLLMAdapter([]))
        traces.log_execution(event_type='http.turn', phase='completed', result={'http_status': 201})
    assert result.tool_status == 'NEEDS_INPUT' and not result.error
    path = traces.trace_paths(root=tmp_path, conversation_id='bound')[0]
    events = [resolve(json.loads(line), path.parent) for line in path.read_text(encoding='utf-8').splitlines()]
    assert any(e['event_type'] == 'agent.continuation' and e['result']['llm_skipped'] for e in events)
    assert not any(e['event_type'] == 'llm.attempt' for e in events)
    metrics = json.loads((path.parent / 'metrics.json').read_text(encoding='utf-8'))
    assert metrics['llm']['calls'] == metrics['llm']['tokens']['total_tokens'] == 0
    assert [t['tool_name'] for t in metrics['tools']] == ['plan_trip']


def test_chat_question_trace_and_metrics_viewer(tmp_path, monkeypatch, capsys):
    from orchestrator_support import chat, planning_call
    from test_graph_workflow import workflow
    from ai.trace_view import main
    monkeypatch.setitem(traces._settings, 'trace_root', tmp_path)
    monkeypatch.setattr(traces, 'testing_process', lambda: False)
    composer = MockLLMAdapter([])
    with traces.runtime_trace(enabled=True), traces.diagnostic_scope(conversation_id='chat-new', run_id='turn-new'):
        result = chat(workflow(), 'Lập lịch', planning_call(), composer=composer)
        traces.log_execution(event_type='http.turn', phase='completed', result={'http_status': 201})
    assert result.tool_status == 'NEEDS_INPUT' and not composer.requests
    path = traces.trace_paths(root=tmp_path, conversation_id='chat-new')[0]
    events = [resolve(json.loads(line), path.parent) for line in path.read_text(encoding='utf-8').splitlines()]
    kinds = {e['event_type'] for e in events}
    assert {'chat.context', 'answer.binding', 'question.fields', 'question.issued',
            'question.rendered', 'response.route'} <= kinds
    routing = next(e for e in events if e['event_type'] == 'response.route')
    assert routing['result']['composer_skipped'] is True
    metrics = json.loads((path.parent / 'metrics.json').read_text(encoding='utf-8'))
    assert metrics['llm']['calls'] == 1 and 'llm_composer' not in metrics['by_agent']
    monkeypatch.setattr('sys.argv', ['trace_view', '--root', str(tmp_path), '--conversation-id',
                                    'conversation001', '--run-id', 'run001', '--mode', 'metrics'])
    main()
    assert 'chat-new' in capsys.readouterr().out


def test_chat_memory_metrics_keep_budget_and_failed_compaction_with_raw_validation(tmp_path, monkeypatch):
    from orchestrator_support import chat, finish
    from test_chat_memory import snapshot
    from test_graph_workflow import workflow

    monkeypatch.setitem(traces._settings, 'trace_root', tmp_path)
    monkeypatch.setattr(traces, 'testing_process', lambda: False)
    malformed = {'user_needs': [{'text': 'original', 'source_seqs': [1000]}]}
    summarizer = MockLLMAdapter([{'kind': 'final', 'output': malformed,
                                 'token_usage': {'total_tokens': 30}}] * 2)
    with traces.runtime_trace(enabled=True), traces.diagnostic_scope(conversation_id='memory', run_id='memory-run'):
        result = chat(workflow(), 'Hello', finish('conversation'), memory=snapshot(), summarizer_llm=summarizer)
        traces.log_execution(event_type='http.turn', phase='completed', result={'http_status': 201})
    assert result.reply == 'OK' and result.memory_update is None
    path = traces.trace_paths(root=tmp_path, conversation_id='memory')[0]
    metrics = json.loads((path.parent / 'metrics.json').read_text(encoding='utf-8'))
    assert metrics['memory']['compaction_attempts'] == 1
    attempt, = metrics['memory']['compactions']
    assert attempt['status'] == 'failed' and attempt['error'] == 'INVALID_AGENT_OUTPUT'
    assert attempt['duration_ms'] >= 0 and attempt['validation_retries'] == 1
    assert metrics['memory']['peak_context_bytes'] == metrics['memory']['contexts'][0]['selected_bytes']
    assert metrics['by_agent']['rolling_summarizer']['tokens']['total_tokens'] == 60
    events = [resolve(json.loads(line), path.parent) for line in path.read_text(encoding='utf-8').splitlines()]
    assert any(event['event_type'] == 'llm.output_validation'
               and event['input']['response_output'] == malformed for event in events)
