"""Run the v2 conversations through the existing HTTP chat API and export native traces."""
import argparse
import hashlib
import json
import os
import re
import time
from datetime import datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler
from uuid import uuid4
from zoneinfo import ZoneInfo

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from evals.v2.artifacts import (export_turn, generate_report, read_json, review_template, write_json)


ROOT = Path(__file__).resolve().parent
DEFAULT_SOURCE = ROOT.parents[1] / 'ai' / 'logs' / 'conversations'
DEMO_EMAIL = 'demo@example.com'
DEMO_PASSWORD = '123456'


def validate_dataset(dataset):
    """Validate authoring structure only. Semantic checks belong to offline review."""
    if dataset.get('dataset_id') != 'travel_chat_eval_v2' or type(dataset.get('version')) is not int:
        raise ValueError('Expected a versioned travel_chat_eval_v2 dataset')
    for scenario in dataset['scenarios']:
        for turn in scenario['turns']:
            expected = turn['orchestrator_expected']
            output = turn['agent_output_expected']
            if expected['mode'] not in {'direct', 'tool', 'multi_tool', 'conditional'}:
                raise ValueError('Unsupported orchestrator mode')
            if not expected['tool_paths'] or not isinstance(turn['user'], str) or not turn['user'].strip():
                raise ValueError('Each turn needs user text and tool paths')
            if type(turn.get('requires_accepted_itinerary')) is not bool:
                raise ValueError('requires_accepted_itinerary must be boolean')
            for path in expected['tool_paths']:
                for call in path:
                    if not call['tool'] or not call['required_args'] or not all(
                            isinstance(item, str) and item.strip() for item in call['required_args']):
                        raise ValueError('Each call needs a tool and explicit argument checks')
            if not output['required_content'] or not output.get('clarification_expected'):
                raise ValueError('Each turn needs content and clarification checks')


def accepted_itinerary_id(body):
    """Observe public typed completion evidence, without grading or altering it."""
    if not isinstance(body, dict) or body.get('error_code'):
        return None
    if body.get('planning_outcome') != 'completed' and body.get('workflow_status') != 'completed':
        return None
    assistant = body.get('assistant')
    identity = body.get('itinerary_id') or (assistant.get('itinerary_id') if isinstance(assistant, dict) else None)
    return identity if isinstance(identity, str) and identity.strip() else None


def operation_evidence(turn, prior_id, body):
    current_id = accepted_itinerary_id(body)
    evidence = dict(requires_accepted_itinerary=turn['requires_accepted_itinerary'],
                    prior_accepted_itinerary_id=prior_id,
                    response_accepted_itinerary_id=current_id,
                    prerequisite_observation=('observed' if prior_id else 'not_observed')
                    if turn['requires_accepted_itinerary'] else 'not_required',
                    grading='offline_review_required')
    if turn.get('planning_intent') in {'create', 'modify', 'resume'}:
        evidence['new_itinerary_observation'] = ('observed' if current_id and current_id != prior_id
                                                else 'not_observed')
    return evidence


class DemoAuthSettings(BaseSettings):
    """Read only authentication configuration; never initialize the backend or database."""
    model_config = SettingsConfigDict(env_file=ROOT.parents[1] / 'backend' / '.env',
                                     extra='ignore', hide_input_in_errors=True)
    supabase_url: str
    supabase_publishable_key: SecretStr


def demo_access_token(*, timeout=30, settings=None):
    """Sign in only when explicitly running eval. Keep password and tokens out of artifacts."""
    settings = settings if settings is not None else DemoAuthSettings()
    parsed = urlsplit(settings.supabase_url)
    if (parsed.scheme not in {'http', 'https'} or not parsed.hostname or parsed.username
            or parsed.password or parsed.query or parsed.fragment):
        raise ValueError('SUPABASE_URL must be an HTTP(S) URL without credentials, query or fragment')
    request = Request(settings.supabase_url.rstrip('/') + '/auth/v1/token?grant_type=password',
        method='POST', headers={'Content-Type': 'application/json',
            'apikey': settings.supabase_publishable_key.get_secret_value()},
        data=json.dumps({'email': DEMO_EMAIL, 'password': DEMO_PASSWORD}).encode('utf-8'))
    try:
        with build_opener(NoRedirect()).open(request, timeout=timeout) as response:
            data = json.loads(response.read().decode('utf-8'))
    except HTTPError as exc:
        status = exc.code
        exc.close()
        raise ValueError(f'Demo sign-in failed (HTTP {status}); no guest fallback or account changes were made') from None
    except (TimeoutError, URLError, OSError, ValueError):
        raise ValueError('Demo sign-in unavailable or returned an invalid response') from None
    if (not isinstance(data, dict) or not isinstance(data.get('access_token'), str)
            or not data['access_token'].strip() or not isinstance(data.get('user'), dict)
            or not isinstance(data['user'].get('email'), str)
            or data['user']['email'].lower() != DEMO_EMAIL):
        raise ValueError('Demo sign-in did not return an access token for the configured demo account')
    return data['access_token']


def safe_name(value):
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,95}', value):
        raise ValueError('Batch/slug must use English letters, digits, hyphens or underscores (max 96 chars)')
    return value


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # Do not forward credentials or resubmit writes to another endpoint.


class ChatAPI:
    def __init__(self, base_url, *, token=None, anonymous=False, timeout=600):
        parsed = urlsplit(base_url)
        if (parsed.scheme not in {'http', 'https'} or not parsed.hostname or parsed.username
                or parsed.password or parsed.query or parsed.fragment):
            raise ValueError('Use an HTTP(S) base URL without credentials, query or fragment')
        self.base_url = base_url.rstrip('/')
        self.headers = {'Content-Type': 'application/json'}
        self.timeout = timeout
        self.auth_mode = 'account' if token else 'anonymous'
        self.opener = build_opener(NoRedirect())
        if token:
            self.headers['Authorization'] = 'Bearer ' + token
        elif anonymous:
            reply = self.request('POST', '/api/v1/chat/anonymous-sessions', {})
            if reply['status'] != 201:
                raise ValueError('Cannot create anonymous session; verify the backend/database')
            self.headers['X-Anonymous-Session-ID'] = reply['body']['anonymous_session_id']
        else:
            raise ValueError('Set the access-token environment variable or explicitly use --anonymous')

    def request(self, method, path, body=None):
        request = Request(self.base_url + path, method=method, headers=self.headers,
                          data=json.dumps(body, ensure_ascii=False).encode('utf-8') if body is not None else None)
        started = time.perf_counter()
        try:
            response = self.opener.open(request, timeout=self.timeout)
        except HTTPError as exc:
            response = exc
        with response:
            text = response.read().decode('utf-8')
            try:
                value = json.loads(text)
            except ValueError:
                value = {'unparsed_response': text}
            return dict(status=response.code, body=value,
                        run_id=response.headers.get('X-Trace-Run-ID'),
                        duration_ms=round((time.perf_counter() - started) * 1000, 3))


def prepare(root, batch_id, dataset_path, selected=()):
    root = Path(root)
    safe_name(batch_id)
    dataset = read_json(dataset_path)
    validate_dataset(dataset)
    slugs, ids = set(), set()
    for scenario in dataset['scenarios']:
        slug = safe_name(scenario['slug'])
        if slug in slugs or scenario['id'] in ids:
            raise ValueError('Duplicate scenario ID or slug')
        slugs.add(slug)
        ids.add(scenario['id'])
        turns = [turn['id'] for turn in scenario['turns']]
        if turns != [f'T{i}' for i in range(1, len(turns) + 1)]:
            raise ValueError('Turn IDs must be sequential T1, T2, ...')
    if set(selected) - ids:
        raise ValueError('Unknown scenario IDs: ' + ', '.join(sorted(set(selected) - ids)))
    report_dir = root / 'reports' / batch_id
    report_dir.mkdir(parents=True, exist_ok=False)  # A new invocation never overwrites an earlier run.
    frozen = json.dumps(dataset, ensure_ascii=False, indent=2) + '\n'
    (report_dir / 'dataset.json').write_text(frozen, encoding='utf-8')
    manifest = dict(batch_id=batch_id, status='prepared', dataset_version=dataset['version'],
        dataset_id=dataset['dataset_id'],
        dataset_sha256=hashlib.sha256(frozen.encode('utf-8')).hexdigest(),
        created_at=datetime.now(ZoneInfo('Asia/Bangkok')).isoformat(),
        selected_scenarios=list(selected) or [s['id'] for s in dataset['scenarios']],
        scenarios={}, transport='http')
    write_json(report_dir / 'manifest.json', manifest)
    for scenario in dataset['scenarios']:
        for index, turn in enumerate(scenario['turns'], 1):
            folder = root / 'trace' / scenario['slug'] / batch_id / f'turn_{index:02d}'
            folder.mkdir(parents=True, exist_ok=False)
            write_json(folder / 'expected.json', turn)
            write_json(folder / 'review.json', review_template(turn))
    generate_report(root, batch_id)
    return manifest, dataset


def run_batch(root, batch_id, api, source_root):
    root = Path(root)
    manifest_path = root / 'reports' / safe_name(batch_id) / 'manifest.json'
    manifest = read_json(manifest_path)
    if manifest['status'] != 'prepared':
        raise ValueError('Run only a newly prepared batch; use a new batch ID for another execution')
    dataset = read_json(manifest_path.parent / 'dataset.json')
    manifest['status'] = 'running'
    manifest['source_trace_root'] = str(Path(source_root).resolve())
    if isinstance(api, ChatAPI):
        manifest.update(base_url=api.base_url, auth_mode=api.auth_mode, timeout_seconds=api.timeout)
        if getattr(api, 'auth_email', None):
            manifest['auth_email'] = api.auth_email
    write_json(manifest_path, manifest)
    try:
        for scenario in dataset['scenarios']:
            if scenario['id'] not in manifest['selected_scenarios']:
                continue
            record = dict(status='running', errors=0,
                          run_date=datetime.now(ZoneInfo('Asia/Bangkok')).date().isoformat())
            manifest['scenarios'][scenario['id']] = record
            write_json(manifest_path, manifest)
            try:
                created = api.request('POST', '/api/v1/chat/conversations',
                                      {'title': f"Eval {batch_id} {scenario['slug']}"[:250]})
                if created['status'] != 201:
                    record.update(status='failed', error='conversation_creation_failed', http_status=created['status'])
                    continue
                conversation_id = created['body']['conversation_id']
                record['conversation_id'] = conversation_id
                last_accepted_id = None
                for index, turn in enumerate(scenario['turns'], 1):
                    folder = root / 'trace' / scenario['slug'] / batch_id / f'turn_{index:02d}'
                    context = api.request('GET', f'/api/v1/chat/conversations/{conversation_id}')
                    if context['status'] != 200:
                        record.update(status='failed', error='conversation_context_unavailable')
                        break
                    references = context['body'].get('turn_context')
                    if not isinstance(references, dict):
                        record.update(status='failed', error='missing_server_turn_context')
                        break
                    # Forward server-owned binding fields, never infer question/option IDs from text.
                    payload = dict(references, conversation_id=conversation_id,
                                   input_id=str(uuid4()), content=turn['user'])
                    write_json(folder / 'request.json', payload)
                    write_json(folder / 'context_before.json', context['body'])
                    meta = dict(scenario_id=scenario['id'], turn_id=turn['id'], user_input=turn['user'],
                        conversation_id=conversation_id, input_id=payload['input_id'], status='in_progress',
                        started_at=datetime.now(ZoneInfo('Asia/Bangkok')).isoformat())
                    write_json(folder / 'turn.json', meta)
                    print(f"{scenario['id']} {turn['id']}: sending", flush=True)
                    try:
                        response = api.request('POST', '/api/v1/chat/messages', payload)
                    except (TimeoutError, URLError, OSError) as exc:
                        # It may already be committed. Preserve the exact input_id/body; do not advance state.
                        meta.update(status='failed', transport_error=type(exc).__name__)
                        write_json(folder / 'turn.json', meta)
                        record.update(status='failed', error='ambiguous_transport_failure')
                        break
                    http_ok = 200 <= response['status'] < 300
                    application_error = (response['body'].get('error_code') if isinstance(response['body'], dict)
                                         else 'INVALID_HTTP_RESPONSE')
                    meta.update(status='completed' if http_ok and not application_error else 'failed',
                        http_status=response['status'], run_id=response['run_id'],
                        error_code=application_error,
                        client_duration_ms=response['duration_ms'], response=response['body'])
                    meta['operation_evidence'] = operation_evidence(turn, last_accepted_id, response['body'])
                    observed_id = accepted_itinerary_id(response['body'])
                    if observed_id:
                        last_accepted_id = observed_id
                    record['errors'] += int(not http_ok or bool(application_error))
                    write_json(folder / 'response.json', response['body'])
                    write_json(folder / 'turn.json', meta)
                    # Native HTTP completion can be flushed just after the client receives its body.
                    measurements, notes = export_turn(folder, meta, source_root)
                    if notes and meta['run_id']:
                        time.sleep(0.2)
                        export_turn(folder, meta, source_root)
                    print(f"{scenario['id']} {turn['id']}: {meta['status']} ({measurements['total_duration_ms']} ms)", flush=True)
                    if not http_ok:
                        record.update(status='failed', error='http_turn_failed')
                        break
                else:
                    record['status'] = 'completed_with_errors' if record['errors'] else 'completed'
            except (ValueError, OSError, KeyError) as exc:
                record.update(status='failed', error=type(exc).__name__)
            finally:
                write_json(manifest_path, manifest)
                generate_report(root, batch_id)
        statuses = {r['status'] for r in manifest['scenarios'].values()}
        manifest['status'] = ('failed' if statuses - {'completed', 'completed_with_errors'} else
                              'completed_with_errors' if 'completed_with_errors' in statuses else 'completed')
    except BaseException:
        manifest['status'] = 'interrupted'
        raise
    finally:
        write_json(manifest_path, manifest)
        generate_report(root, batch_id)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument('--prepare', action='store_true', help='Create folders and an unrun report, without API calls')
    action.add_argument('--report', metavar='BATCH', help='Refresh native traces and aggregate saved reviews, without API calls')
    parser.add_argument('--batch', help='New unique batch folder name; defaults to timestamp + random suffix')
    parser.add_argument('--scenario', action='append', default=[], help='Scenario ID, e.g. DL-01; repeat to select several')
    parser.add_argument('--base-url', default='http://127.0.0.1:8001')
    auth = parser.add_mutually_exclusive_group()
    auth.add_argument('--token-env', help='Explicit override: environment variable containing an account access token')
    auth.add_argument('--anonymous', action='store_true', help='Explicit guest override; default is the demo account')
    parser.add_argument('--timeout', type=float, default=600)
    parser.add_argument('--source-trace-root', type=Path, default=DEFAULT_SOURCE,
                        help='Local mounted backend AI_TRACE_ROOT directory')
    args = parser.parse_args(argv)
    if args.report:
        safe_name(args.report)
        generate_report(ROOT, args.report, args.source_trace_root)
    else:
        batch = args.batch or datetime.now(ZoneInfo('Asia/Bangkok')).strftime('%Y%m%d-%H%M%S-') + uuid4().hex[:6]
        api = None
        if not args.prepare:
            if args.anonymous:
                token = None
            elif args.token_env:
                token = os.environ.get(args.token_env)
                if not token:
                    parser.error('The explicitly selected access-token environment variable is empty')
            else:
                token = demo_access_token(timeout=min(args.timeout, 30))
            api = ChatAPI(args.base_url, token=token, anonymous=args.anonymous, timeout=args.timeout)
            if not args.anonymous and not args.token_env:
                api.auth_email = DEMO_EMAIL
        prepare(ROOT, batch, ROOT / 'dataset.json', args.scenario)
        if api is not None:
            run_batch(ROOT, batch, api, args.source_trace_root)
        print(f'Batch: {batch}', flush=True)
    print(str(ROOT / 'report.md'), flush=True)


if __name__ == '__main__':
    main()
