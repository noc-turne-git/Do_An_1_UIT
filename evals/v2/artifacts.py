"""Read-only trace exports and eval reports; never reinterpret or change model output."""
import csv
import io
import json
import math
import shutil
import statistics
from pathlib import Path

from ai.trace_view import resolve


PERFORMANCE = ('total_duration_ms', 'orchestrator_duration_ms',
               'tool_execution_duration_ms', 'composer_duration_ms')
TOKENS = ('input_tokens', 'output_tokens', 'total_tokens', 'orchestrator_tokens', 'composer_tokens')
BOOLEAN = ('mode_tool_correct', 'routing_correct', 'schema_valid', 'clarification_correct')
RATES = ('required_args_pass_rate', 'required_content_pass_rate', 'judge_pass_rate')
QUALITY = ('mode_tool_correct', 'required_args_pass_rate', 'routing_correct', 'schema_valid',
           'required_content_pass_rate', 'judge_pass_rate', 'clarification_correct')
METRICS = PERFORMANCE + TOKENS + QUALITY


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')


def number(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def strict_sum(values):
    values = list(values)
    return sum(values) if all(number(value) for value in values) else None


def numeric_metrics(raw, client_duration_ms=None):
    """Only finalized, complete accounting can establish that an absent component used zero."""
    values = dict.fromkeys(PERFORMANCE + TOKENS)
    values['total_duration_ms'] = client_duration_ms
    if not raw or not raw.get('finalized'):
        return values
    if number(raw.get('duration_ms')):
        values['total_duration_ms'] = raw['duration_ms']
    calls = raw.get('llm_calls')
    for agent, duration, tokens in (
        ('llm_orchestrator', 'orchestrator_duration_ms', 'orchestrator_tokens'),
        ('llm_composer', 'composer_duration_ms', 'composer_tokens'),
    ):
        if isinstance(calls, list):
            selected = [c for c in calls if c.get('agent') == agent]
            values[duration] = strict_sum(c.get('duration_ms') for c in selected)
            values[tokens] = strict_sum((c.get('usage') or {}).get('total_tokens') for c in selected)
    tools = raw.get('tools')
    if isinstance(tools, list):
        # The existing collector already deduplicates call_id/span; replay has no agent.tool execution.
        values['tool_execution_duration_ms'] = strict_sum(
            tool.get('duration_ms') for tool in tools if tool.get('agent') == 'llm_orchestrator')
    for field in TOKENS[:3]:
        value = ((raw.get('llm') or {}).get('tokens') or {}).get(field)
        values[field] = value if number(value) else None
    return values


def review_template(turn):
    metrics = {name: dict(applicable=None, value=None, reason='', evidence=[]) for name in BOOLEAN}
    for name in RATES:
        metrics[name] = dict(applicable=None, passed=None, total=None, reason='', evidence=[])
    if not turn['agent_output_expected'].get('judge_checks'):
        metrics['judge_pass_rate']['applicable'] = False
    return dict(reviewer=None, metrics={name: metrics[name] for name in QUALITY})


def read_review(path):
    """Validate evaluator annotations only; no semantic grading or model-output repair."""
    review = read_json(path) if Path(path).exists() else {}
    result = {}
    for name in QUALITY:
        entry = (review.get('metrics') or {}).get(name) or {}
        applicable = entry.get('applicable')
        if applicable is not None and type(applicable) is not bool:
            raise ValueError(f'{path}: {name}.applicable must be boolean or null')
        value, passed, total = entry.get('value'), entry.get('passed'), entry.get('total')
        if name in BOOLEAN:
            if value is not None and type(value) is not bool:
                raise ValueError(f'{path}: {name}.value must be boolean or null')
            numerator, denominator = (int(value), 1) if value is not None else (0, 0)
        else:
            if passed is None and total is None:
                numerator, denominator = 0, 0
            elif type(passed) is int and type(total) is int and 0 <= passed <= total and total > 0:
                numerator, denominator = passed, total
                value = passed / total
            else:
                raise ValueError(f'{path}: {name} needs integers 0 <= passed <= total and total > 0')
        if denominator:
            if applicable is not True:
                raise ValueError(f'{path}: scored {name} must be applicable=true')
            if not review.get('reviewer') or not entry.get('reason') or not entry.get('evidence'):
                raise ValueError(f'{path}: scored {name} needs reviewer, reason and evidence')
        result[name] = dict(value=value if denominator else None, numerator=numerator,
                            denominator=denominator, applicable=applicable,
                            reason=entry.get('reason', ''), evidence=entry.get('evidence', []))
    return result


def collect_source(source_root, conversation_id, run_id):
    from ai.logging import trace_paths
    if not conversation_id or not run_id:
        return None
    matches = trace_paths(root=source_root, conversation_id=conversation_id, run_id=run_id)
    if len(matches) > 1:
        raise ValueError('More than one source trace matches the same conversation/run IDs')
    return matches[0].parent if matches else None


def accounted_sequence(events):
    """Sequence that finalized metrics must match: the terminal http.turn event.

    The logger finalizes metrics.json at http.turn, then closes the outer user_turn span.
    Any other later event is outside that accounting, so the trace is not complete.
    """
    terminal = [e['sequence'] for e in events if e.get('event_type') == 'http.turn'
                and e.get('phase') in {'completed', 'failed', 'cancelled'}]
    if not terminal:
        return None
    later = [e for e in events if e['sequence'] > terminal[-1]]
    if any(e.get('event_type') != 'span' or e.get('step') != 'user_turn' for e in later):
        return None
    return terminal[-1]


def expanded_calls(events, calls):
    """Attach the actual inputs/outputs to each measured attempt, keeping evidence sequence IDs."""
    output = []
    for call in calls:
        start, end = call['sequence'], call.get('response_sequence')
        attempt = next((event for event in events if event.get('sequence') == start), {})
        span_id = attempt.get('span_id')
        def same_agent(event):
            data = event.get('result') or {}
            agent = event.get('agent') or (data.get('agent') if isinstance(data, dict) else None)
            return agent == call.get('agent') and event.get('span_id') == span_id
        requests = [event for event in events if event.get('event_type') == 'llm.request'
                    and event['sequence'] < start and same_agent(event)]
        # Failed attempts have no response_sequence: stop before the next attempt in this span.
        if end is None:
            following = [e['sequence'] for e in events if e['sequence'] > start and same_agent(e)
                         and e.get('event_type') == 'llm.attempt']
            end = min(following) - 1 if following else max((e['sequence'] for e in events), default=start)
        window = [e for e in events if start <= e['sequence'] <= end and same_agent(e)]
        responses = [e for e in window if e.get('event_type') in {'llm.response', 'llm.response_validation'}]
        request = requests[-1] if requests else None
        output.append(dict(call, request_sequence=request['sequence'] if request else None,
            input=(request.get('result') or {}).get('request') if request else None,
            output=responses[-1].get('result') if responses else None,
            provider_events=[dict(sequence=e['sequence'], event_type=e['event_type'],
                input=e.get('input'), output=e.get('result'), error=e.get('error'))
                for e in window if e.get('event_type', '').startswith('llm.provider')]))
    return output


def export_turn(folder, meta, source_root):
    """Keep byte-for-byte native events/payloads and a fully expanded chronological view."""
    folder = Path(folder)
    source = collect_source(source_root, meta.get('conversation_id'), meta.get('run_id'))
    notes, events, raw = [], [], None
    if source is None:
        notes.append('Native trace not found; run report again with the correct --source-trace-root.')
    else:
        target = folder / 'raw'
        shutil.copytree(source, target, dirs_exist_ok=True)
        path = target / 'events.jsonl'
        for line_no, line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
            try:
                events.append(resolve(json.loads(line), target))
            except (ValueError, OSError) as exc:
                notes.append(f'Cannot resolve native event line {line_no}: {type(exc).__name__}')
        if (target / 'metrics.json').exists():
            try:
                raw = read_json(target / 'metrics.json')
            except (ValueError, OSError):
                notes.append('Native metrics.json cannot be read; keep raw evidence for inspection.')
        sequence = None if notes else accounted_sequence(events)
        if not (sequence is not None and raw and raw.get('finalized') and
                raw.get('run_id') == meta.get('run_id') and
                raw.get('last_sequence') == sequence):
            notes.append('Trace is incomplete or metrics are not finalized; component accounting is unknown.')
            raw = None
    measurements = numeric_metrics(raw, meta.get('client_duration_ms'))
    write_json(folder / 'metrics.json', measurements)
    # Full input/output for every instrumented boundary. Zero without a terminal measurement is unknown.
    stages = []
    for event in events:
        data = event.get('result')
        measurement = event.get('duration_ms')
        if event.get('phase') in {'started', 'prepared', 'called'} or measurement == 0:
            measurement = None
        stages.append(dict(sequence=event.get('sequence'), timestamp=event.get('timestamp'),
            component=event.get('step'), agent=event.get('agent') or
                (data.get('agent') if isinstance(data, dict) else None),
            event_type=event.get('event_type'), phase=event.get('phase'),
            span_id=event.get('span_id'), parent_span_id=event.get('parent_span_id'),
            input=event.get('input'), output=data, error=event.get('error'),
            duration_ms=measurement, token_usage=(data.get('token_usage')
                if isinstance(data, dict) else None)))
    calls = expanded_calls(events, raw.get('llm_calls', [])) if raw else None
    write_json(folder / 'stages.json', dict(user_input=meta['user_input'],
        assistant_output=meta.get('response'), notes=notes,
        llm_calls=calls, stages=stages))
    write_trace_markdown(folder, meta, measurements, stages, calls, notes)
    return measurements, notes


def fenced(value):
    text = json.dumps(value, ensure_ascii=False, indent=2)
    fence = '```'
    while fence in text:
        fence += '`'
    return f'{fence}json\n{text}\n{fence}\n'


def write_trace_markdown(folder, meta, measurements, stages, calls, notes):
    lines = [f"# {meta['scenario_id']} / {meta['turn_id']}", '',
        f"Conversation: `{meta.get('conversation_id')}` · Run: `{meta.get('run_id')}`", '',
        '## User input', '', meta['user_input'], '', '## Final HTTP response', '',
        fenced(meta.get('response')), '## Measurements', '', fenced(measurements)]
    if notes:
        lines += ['## Trace notes', '', *notes, '']
    lines += ['## LLM attempts (duration and token usage)', '',
        'Each attempt, including retries, is listed once. Null means unavailable.', '',
        fenced(calls),
        '## Complete stage timeline', '',
        'Inputs/outputs below are expanded, without truncation. Native evidence is in raw/events.jsonl and raw/payloads/.',
        'Code stages have no separate token usage; LLM attempts above are authoritative. A skipped composer has no LLM stage.', '']
    for stage in stages:
        lines += [f"### Event {stage['sequence']}: {stage['component']} / {stage['phase']}", '', fenced(stage)]
    (folder / 'trace.md').write_text('\n'.join(lines), encoding='utf-8')


def coverage(values, metric):
    applicable = [v[metric] for v in values if v[metric]['applicable'] is not False]
    measured = [v for v in applicable if v['denominator']]
    numerator = sum(v['numerator'] for v in measured)
    denominator = sum(v['denominator'] for v in measured)
    return dict(value=numerator / denominator if denominator else None,
        numerator=numerator, denominator=denominator, measured=len(measured),
        applicable=len(applicable), missing=len(applicable) - len(measured),
        not_applicable=len(values) - len(applicable))


def render_report(manifest, scenarios, dataset_summary, link_prefix=''):
    lines = ['# Eval v2 report', '', f"Batch: `{manifest['batch_id']}` · Status: `{manifest['status']}`", '',
        f"Dataset revision: {manifest['dataset_version']} · SHA-256: `{manifest['dataset_sha256']}`", '',
        'N/A = not run, not reviewed, not applicable or unavailable; see report.json for coverage and reasons.',
        'Duration/token: sum per scenario, median across measured scenario totals. Quality: micro-average per metric.',
        'No combined score. HTTP/tool failures stay in the report. All quality metrics require offline review.', '',
        f"[CSV]({link_prefix}report.csv) · [JSON + coverage]({link_prefix}report.json) · [Manifest]({link_prefix}manifest.json)", '']
    for label, names in (('Performance (ms)', PERFORMANCE), ('Token usage', TOKENS),
                         ('Orchestrator quality', QUALITY[:3]), ('Agent output quality', QUALITY[3:])):
        lines += [f'## {label}', '', '| Scenario | Turns executed/planned | ' + ' | '.join(names) + ' |',
                  '| --- | --- | ' + ' | '.join('---:' for _ in names) + ' |']
        for row in [*scenarios, dataset_summary]:
            display = []
            for name in names:
                value = row['metrics'][name]['value']
                display.append('N/A' if value is None else (f'{value:.1%}' if name in QUALITY else f'{value:,.3f}'.rstrip('0').rstrip('.')))
            lines.append(f"| {row['scenario_id']} | {row['executed_turns']}/{row['planned_turns']} | " + ' | '.join(display) + ' |')
        lines.append('')
    lines += ['## Review coverage', '', '| Scenario | ' + ' | '.join(QUALITY) + ' |',
              '| --- | ' + ' | '.join('---:' for _ in QUALITY) + ' |']
    for row in [*scenarios, dataset_summary]:
        lines.append('| ' + row['scenario_id'] + ' | ' + ' | '.join(
            f"{row['metrics'][name]['measured']}/{row['metrics'][name]['applicable']}" for name in QUALITY) + ' |')
    lines += ['', 'Coverage = measured/applicable turns, not another quality metric. Raw outputs and rubric are stored per turn.', '']
    lines += ['## Itinerary evidence', '',
              'Structural observations only; semantic success still requires offline artifact/Validator review.',
              'A missing itinerary is not evidence that analysis or editing worked. These are evidence counts, not additional metrics.', '',
              '| Scenario | Planned new-itinerary requests | New artifact observed | Planned operations requiring a prior itinerary | Prior artifact observed |',
              '| --- | ---: | ---: | ---: | ---: |']
    for row in [*scenarios, dataset_summary]:
        evidence = row.get('operation_evidence', {})
        lines.append(f"| {row['scenario_id']} | " + ' | '.join(str(evidence.get(key, 0)) for key in
            ('new_itinerary_requests', 'new_itinerary_observed', 'prior_itinerary_required', 'prior_itinerary_observed')) + ' |')
    lines.append('')
    return '\n'.join(lines)


def generate_report(root, batch_id, source_root=None):
    """Refresh exports and aggregate the frozen dataset, including unexecuted turns."""
    root = Path(root)
    report_dir = root / 'reports' / batch_id
    manifest = read_json(report_dir / 'manifest.json')
    dataset = read_json(report_dir / 'dataset.json')
    summaries, turn_rows = [], []
    for scenario in dataset['scenarios']:
        rows = []
        for turn in scenario['turns']:
            folder = root / 'trace' / scenario['slug'] / batch_id / f"turn_{int(turn['id'][1:]):02d}"
            meta_path = folder / 'turn.json'
            meta = read_json(meta_path) if meta_path.exists() else {}
            if source_root is not None and meta.get('run_id'):
                export_turn(folder, meta, source_root)
            values = (read_json(folder / 'metrics.json') if (folder / 'metrics.json').exists()
                      else dict.fromkeys(PERFORMANCE + TOKENS))
            review = read_review(folder / 'review.json')
            row = dict(scenario_id=scenario['id'], turn_id=turn['id'], status=meta.get('status', 'not_run'),
                user_input=turn['user'], conversation_id=meta.get('conversation_id'), run_id=meta.get('run_id'),
                trace_path=folder.relative_to(root).as_posix() if meta else None,
                metrics=values, quality=review, operation_evidence=meta.get('operation_evidence'),
                planning_intent=turn.get('planning_intent'),
                requires_accepted_itinerary=turn['requires_accepted_itinerary'])
            rows.append(row)
            turn_rows.append(row)
        metrics = {}
        for name in PERFORMANCE + TOKENS:
            measured = sum(number(row['metrics'].get(name)) for row in rows)
            metrics[name] = dict(value=strict_sum(row['metrics'].get(name) for row in rows),
                measured=measured, applicable=len(rows), missing=len(rows) - measured)
        for name in QUALITY:
            metrics[name] = coverage([row['quality'] for row in rows], name)
        summaries.append(dict(scenario_id=scenario['id'], slug=scenario['slug'],
            planned_turns=len(rows), executed_turns=sum(row['status'] in {'completed', 'failed'} for row in rows),
            metrics=metrics, operation_evidence=operation_counts(rows)))
    dataset_metrics = {}
    for name in PERFORMANCE + TOKENS:
        known = [s['metrics'][name]['value'] for s in summaries if number(s['metrics'][name]['value'])]
        dataset_metrics[name] = dict(value=statistics.median(known) if known else None,
            measured=len(known), applicable=len(summaries), missing=len(summaries) - len(known))
    for name in QUALITY:
        dataset_metrics[name] = coverage([row['quality'] for row in turn_rows], name)
    total = dict(scenario_id='DATASET', planned_turns=len(turn_rows),
        executed_turns=sum(s['executed_turns'] for s in summaries), metrics=dataset_metrics,
        operation_evidence=operation_counts(turn_rows))
    report = dict(batch_id=batch_id, status=manifest['status'], scenarios=summaries,
                  dataset=total, turns=turn_rows)
    write_json(report_dir / 'report.json', report)
    stream = io.StringIO(newline='')
    fields = ['scenario_id', 'planned_turns', 'executed_turns', *METRICS,
              *[f'{name}__{field}' for name in METRICS for field in ('measured', 'applicable', 'missing')]]
    writer = csv.DictWriter(stream, fieldnames=fields)
    writer.writeheader()
    for row in [*summaries, total]:
        flat = {field: row[field] for field in fields[:3]}
        for name in METRICS:
            flat[name] = row['metrics'][name]['value']
            for field in ('measured', 'applicable', 'missing'):
                flat[f'{name}__{field}'] = row['metrics'][name][field]
        writer.writerow(flat)
    (report_dir / 'report.csv').write_text(stream.getvalue(), encoding='utf-8-sig')
    (report_dir / 'report.md').write_text(render_report(manifest, summaries, total), encoding='utf-8')
    (root / 'report.md').write_text(render_report(manifest, summaries, total,
        link_prefix=f'reports/{batch_id}/'), encoding='utf-8')
    return report


def operation_counts(rows):
    return dict(new_itinerary_requests=sum(r.get('planning_intent') in {'create', 'modify', 'resume'} for r in rows),
        new_itinerary_observed=sum((r.get('operation_evidence') or {}).get('new_itinerary_observation') == 'observed' for r in rows),
        prior_itinerary_required=sum(r.get('requires_accepted_itinerary', False) for r in rows),
        prior_itinerary_observed=sum((r.get('operation_evidence') or {}).get('requires_accepted_itinerary', False)
            and (r.get('operation_evidence') or {}).get('prerequisite_observation') == 'observed' for r in rows))
