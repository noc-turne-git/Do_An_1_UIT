"""Continue only never-submitted tail turns after an unsuccessful context GET."""
import json
from datetime import datetime
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo
from evals.v1.run import ChatAPI, demo_access_token
from evals.v1.artifacts import export_turn, write_json

BASE = Path(__file__).resolve().parent
ROOT = BASE.parents[3] / 'evals/v1'
manifest_path = BASE / 'manifest.json'
manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
assert manifest['status'] != 'running', 'Wait for the original runner to finish before updating its manifest.'
record = manifest['scenarios']['VN-07']
assert record['error'] == 'conversation_context_unavailable'
original = dict(record)
dataset = json.loads((BASE / 'dataset.json').read_text(encoding='utf-8'))
scenario = next(s for s in dataset['scenarios'] if s['id'] == 'VN-07')
api = ChatAPI(manifest['base_url'], token=demo_access_token())
conversation_id = record['conversation_id']
recovery = dict(original_record=original, reason='Resume never-submitted T5/T6 after a read-only context failure.',
                started_at=datetime.now(ZoneInfo('Asia/Bangkok')).isoformat(), turns=[])
for index, turn in enumerate(scenario['turns'], 1):
    folder = ROOT / 'trace' / scenario['slug'] / BASE.name / f'turn_{index:02d}'
    if index <= 4:
        assert (folder / 'response.json').exists()
        continue
    assert not (folder / 'turn.json').exists() and not (folder / 'request.json').exists(), 'A submitted turn must never be replayed by this script.'
    context = api.request('GET', f'/api/v1/chat/conversations/{conversation_id}')
    assert context['status'] == 200, context['status']
    refs = context['body']['turn_context']
    assert refs['expected_revision'] == index - 1, 'Conversation has unexpected intervening activity.'
    payload = dict(refs, conversation_id=conversation_id, input_id=str(uuid4()), content=turn['user'])
    write_json(folder / 'request.json', payload)
    write_json(folder / 'context_before.json', context['body'])
    meta = dict(scenario_id=scenario['id'], turn_id=turn['id'], user_input=turn['user'],
                conversation_id=conversation_id, input_id=payload['input_id'], status='in_progress',
                started_at=datetime.now(ZoneInfo('Asia/Bangkok')).isoformat(), recovery=True)
    write_json(folder / 'turn.json', meta)
    print(f"VN-07 {turn['id']}: sending previously unsubmitted turn", flush=True)
    try:
        response = api.request('POST', '/api/v1/chat/messages', payload)
    except BaseException as exc:
        meta.update(status='failed', transport_error=type(exc).__name__)
        write_json(folder / 'turn.json', meta)
        raise
    error = response['body'].get('error_code')
    ok = 200 <= response['status'] < 300
    meta.update(status='completed' if ok and not error else 'failed', http_status=response['status'],
                run_id=response['run_id'], error_code=error, client_duration_ms=response['duration_ms'],
                response=response['body'])
    write_json(folder / 'response.json', response['body'])
    write_json(folder / 'turn.json', meta)
    assert ok, response['status']
    export_turn(folder, meta, manifest['source_trace_root'])
    recovery['turns'].append(dict(turn_id=turn['id'], input_id=meta['input_id'], run_id=meta['run_id'],
                                  context_http_status=context['status'], context_revision=refs['expected_revision']))
    record['errors'] += int(bool(error))
    write_json(BASE / 'recovery.json', recovery)
    print(f"VN-07 {turn['id']}: {meta['status']}", flush=True)
record.pop('error')
record.update(status='completed_with_errors' if record['errors'] else 'completed', recovery_file='recovery.json')
statuses = {r['status'] for r in manifest['scenarios'].values()}
manifest['status'] = ('failed' if statuses - {'completed','completed_with_errors'} else
                      'completed_with_errors' if 'completed_with_errors' in statuses else 'completed')
write_json(manifest_path, manifest)
write_json(BASE / 'recovery.json', recovery)
print('VN-07 resumed without replaying T1–T4', flush=True)
