import asyncio
import json

from ai import logging as traces
from ai.logging import configure_ai_logging, diagnostic_scope, log_execution, mask
from ai.orchestration.request_updates import empty_request


def test_test_process_suppresses_traces_and_redacts_secrets(tmp_path):
    configure_ai_logging(tmp_path / 'execution.jsonl')
    request = empty_request()
    request.meta.raw_prompt = 'call me at private@example.com with sk-secret'
    with diagnostic_scope(conversation_id='conversation-a', run_id='run-a', workflow_id='workflow-a'):
        log_execution(step='workflow.node', event_type='workflow.node', phase='started', result={'request': request})
        log_execution(step='workflow.node', event_type='workflow.node', phase='completed', result={'content': 'private answer'})
    assert not (tmp_path / 'conversations').exists()
    redacted = mask({'request': request.model_dump(mode='json'), 'api_key': 'sk-secret'})
    assert redacted['api_key'] == '[REDACTED_SECRET]'
    assert redacted['request']['meta']['raw_prompt'] == (
        'call me at [REDACTED_EMAIL] with [REDACTED_SECRET]')


def test_concurrent_test_scopes_do_not_write_trace_files(tmp_path):
    configure_ai_logging(tmp_path / 'execution.jsonl')

    async def write(conversation, run):
        with diagnostic_scope(conversation_id=conversation, run_id=run):
            for item in range(10):
                log_execution(step='test', event_type='test.event', result={'item': item})
                await asyncio.sleep(0)

    async def concurrent_writes():
        await asyncio.gather(write('conversation-a', 'run-a'), write('conversation-b', 'run-b'))

    asyncio.run(concurrent_writes())
    assert not (tmp_path / 'conversations').exists()


def test_logging_failure_never_interrupts_execution(tmp_path, monkeypatch):
    configure_ai_logging(tmp_path / 'execution.jsonl')
    monkeypatch.setattr('ai.logging._write_trace', lambda payload: (_ for _ in ()).throw(OSError('disk unavailable')))
    with diagnostic_scope(conversation_id='c', run_id='r'):
        assert log_execution(step='test', result={'safe': True}) is None


def test_numbered_trace_folders_keep_original_ids_and_restart_per_conversation(tmp_path, monkeypatch):
    monkeypatch.setitem(traces._settings, 'trace_root', tmp_path)
    monkeypatch.setattr(traces, 'testing_process', lambda: False)
    monkeypatch.setattr(traces, '_last_sequences', {})

    def write(conversation, run):
        with traces.runtime_trace(enabled=True), diagnostic_scope(conversation_id=conversation, run_id=run):
            log_execution(step='turn', phase='started')
            log_execution(step='turn', phase='completed', result={'text': 'x' * 300})

    write('chat-b', 'turn-z')
    write('chat-a', 'turn-y')
    write('chat-b', 'turn-x')
    traces._last_sequences.clear()
    write('chat-b', 'turn-z')

    first = tmp_path / 'conversation001' / 'runs' / 'run001' / 'events.jsonl'
    second = tmp_path / 'conversation001' / 'runs' / 'run002' / 'events.jsonl'
    other = tmp_path / 'conversation002' / 'runs' / 'run001' / 'events.jsonl'
    assert traces.trace_paths(conversation_id='chat-b') == [first, second]
    assert traces.trace_paths(run_id='turn-z') == [first]
    assert traces.trace_paths(conversation_id='conversation001', run_id='run002') == [second]
    assert traces.trace_paths(conversation_id='chat-a', run_id='run001') == [other]
    assert traces.trace_paths(conversation_id='chat-a', run_id='turn-z') == []
    events = [json.loads(line) for line in first.read_text(encoding='utf-8').splitlines()]
    assert [event['sequence'] for event in events] == [1, 2, 3, 4]
    assert all((event['conversation_id'], event['run_id']) == ('chat-b', 'turn-z') for event in events)
    assert (first.parent / 'summary.md').is_file()
    assert (first.parent / 'payloads' / (events[-1]['result']['$payload'] + '.json')).is_file()


def test_trace_folders_skip_reserved_numbers_and_read_legacy_paths(tmp_path):
    legacy = tmp_path / 'old-chat' / 'runs' / 'old-turn' / 'events.jsonl'
    legacy.parent.mkdir(parents=True)
    legacy.write_text('{}\n', encoding='utf-8')
    assert traces.trace_paths(root=tmp_path, conversation_id='old-chat', run_id='old-turn') == [legacy]

    runs = tmp_path / 'conversation003' / 'runs'
    (runs / 'run999').mkdir(parents=True)
    assert traces._trace_folder(tmp_path, 'conversation', 'new-chat') == tmp_path / 'conversation004'
    assert traces._trace_folder(runs, 'run', 'new-turn') == runs / 'run1000'
