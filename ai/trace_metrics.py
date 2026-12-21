"""Derived turn metrics. JSONL remains the authoritative event stream."""
from copy import deepcopy
from time import monotonic


TOKEN_FIELDS = ('input_tokens', 'cached_input_tokens', 'output_tokens', 'reasoning_tokens', 'total_tokens')


def usage_values(usage):
    usage = usage or {}
    def count(value):
        return value if type(value) is int and value >= 0 else None
    return dict(input_tokens=count(usage.get('input_tokens')),
        cached_input_tokens=count((usage.get('input_tokens_details') or {}).get('cached_tokens')),
        output_tokens=count(usage.get('output_tokens')),
        reasoning_tokens=count((usage.get('output_tokens_details') or {}).get('reasoning_tokens')),
        total_tokens=count(usage.get('total_tokens')))


def aggregate(calls):
    result = {'calls': len(calls), 'retries': sum(c['retry'] > 0 for c in calls),
              'calls_with_usage': sum(c['usage']['total_tokens'] is not None for c in calls)}
    # A turn with no model calls uses zero tokens. Only missing provider
    # usage on an actual attempt makes a total unknown.
    result['tokens'] = {key: (sum(c['usage'][key] for c in calls)
        if all(c['usage'][key] is not None for c in calls) else None) for key in TOKEN_FIELDS}
    result['known_tokens'] = {key: sum(c['usage'][key] or 0 for c in calls) for key in TOKEN_FIELDS}
    return result


class TurnMetrics:
    def __init__(self):
        self.calls, self.tools, self.spans = [], {}, []
        self.active = {}
        self.ticks = {}
        self.result = {'status': 'in_progress', 'duration_ms': None}
        self.memory = {'contexts': [], 'compactions': [], 'persistence': []}

    def observe(self, event):
        data = event.get('result') or {}
        if not isinstance(data, dict):
            data = {}
        kind, phase = event.get('event_type'), event.get('phase')
        memory_group = {'memory.context': 'contexts', 'memory.compaction': 'compactions',
                        'memory.persistence': 'persistence'}.get(kind)
        if memory_group:
            self.memory[memory_group].append(dict(data, status=phase, sequence=event['sequence'],
                duration_ms=event.get('duration_ms'), error=event.get('error')))
        agent = data.get('agent') or event.get('agent')
        key = (event.get('span_id'), agent)
        if kind == 'llm.attempt' and phase == 'started':
            call = dict(agent=agent, model=data.get('model'), provider=data.get('adapter'),
                agent_step=data.get('agent_step'), retry=data.get('retry', 0),
                started_at=event['timestamp'], sequence=event['sequence'], status='in_progress',
                duration_ms=None, usage=usage_values(None), error=None)
            self.calls.append(call)
            self.active[key] = call
            self.ticks[id(call)] = monotonic()
        call = self.active.get(key)
        if call is None and agent:
            call = next((c for c in reversed(self.calls) if c['agent'] == agent
                         and c['status'] == 'in_progress'), None)
        if call is not None:
            if kind == 'llm.provider_request':
                call['provider'] = data.get('provider') or call['provider']
            if kind == 'llm.provider_raw_response':
                response = data.get('response') or {}
                if isinstance(response, dict):
                    call['usage'] = usage_values(response.get('usage'))
            if kind == 'llm.response' and phase == 'received':
                if call['usage']['total_tokens'] is None:
                    call['usage'] = usage_values(data.get('token_usage'))
                call.update(status='completed', duration_ms=data.get('duration_ms'),
                            response_sequence=event['sequence'])
            elif call['status'] == 'in_progress' and (
                    (kind in {'llm.response', 'llm.response_validation'} and phase == 'failed')
                    or (kind == 'agent.event' and phase in {'failed', 'cancelled'})):
                call.update(status=phase, error=event.get('error'),
                    duration_ms=round((monotonic() - self.ticks[id(call)]) * 1000, 3))
        if kind == 'agent.tool':
            identity = (event.get('span_id'), data.get('call_id'))
            tool = self.tools.setdefault(identity, dict(tool_name=data.get('tool_name'),
                call_id=data.get('call_id'), agent=agent, started_at=event['timestamp']))
            tool.update(status=phase, duration_ms=data.get('duration_ms'), error=event.get('error'))
        if kind == 'span' and phase != 'started':
            for (span_id, _), tool in self.tools.items():
                if span_id == event.get('span_id') and tool['status'] == 'called':
                    tool.update(status=phase, duration_ms=event.get('duration_ms'), error=event.get('error'))
            self.spans.append(dict(component=event.get('step'), span_id=event.get('span_id'),
                parent_span_id=event.get('parent_span_id'), status=phase,
                duration_ms=event.get('duration_ms'), sequence=event['sequence']))
        if kind == 'run_turn' and phase in {'completed', 'failed'}:
            self.result.update(status=data.get('tool_status') or data.get('workflow_status') or phase,
                               error=data.get('error') or event.get('error'))
        if kind == 'chat.turn' and phase == 'response_staged' and data.get('error_code'):
            self.result['error'] = data['error_code']
        if kind == 'http.turn' and phase != 'started':
            for pending in self.calls:
                if pending['status'] == 'in_progress':
                    pending.update(status='interrupted', duration_ms=round(
                        (monotonic() - self.ticks[id(pending)]) * 1000, 3))
            self.result.update(status=data.get('final_status') or phase,
                duration_ms=data.get('duration_ms'), stop_reason=data.get('stop_reason'),
                http_status=data.get('http_status'), error=event.get('error') or self.result.get('error'),
                finalized=True)

    def snapshot(self, event):
        groups = {name: aggregate([c for c in self.calls if c['agent'] == name])
                  for name in dict.fromkeys(c['agent'] for c in self.calls)}
        memory = dict(self.memory, compaction_attempts=sum(item.get('attempts', 0)
            for item in self.memory['compactions']),
            peak_context_bytes=max((item['selected_bytes'] for item in self.memory['contexts']), default=0))
        return deepcopy(dict(schema_version=1, conversation_id=event['conversation_id'],
            run_id=event['run_id'], workflow_id=event.get('workflow_id'), trip_id=event.get('trip_id'),
            last_sequence=event['sequence'], updated_at=event['timestamp'],
            **self.result, llm=aggregate(self.calls), by_agent=groups, llm_calls=self.calls,
            tools=list(self.tools.values()), spans=self.spans, memory=memory,
            duration_note='Nested span durations overlap. Use turn duration for total elapsed time.'))


def metrics_markdown(metrics):
    def show(value):
        if value is None:
            return 'N/A'
        return str(round(value, 3)) if isinstance(value, float) else str(value)
    lines = ['## Turn metrics', '',
        f"Status {metrics['status']} · HTTP {show(metrics.get('http_status'))} · "
        f"Duration {show(metrics['duration_ms'])} ms" +
        (f" · Error `{metrics['error']}`" if metrics.get('error') else ''), '',
        '| Agent | Calls | Retries | Input | Cached input | Output | Reasoning | Total |',
        '| --- | --- | --- | --- | --- | --- | --- | --- |']
    for name, group in [*metrics['by_agent'].items(), ('TOTAL', metrics['llm'])]:
        values = [name, group['calls'], group['retries'], *[show(group['tokens'][k]) for k in TOKEN_FIELDS]]
        lines.append('| ' + ' | '.join(map(str, values)) + ' |')
    lines += ['', 'N/A means usage was not fully reported. Known partial totals are in metrics.json.',
              'Cached input and reasoning are subsets, not extra tokens. Nested durations overlap.', '',
              '| LLM call | Model | Retry | Status | Duration ms |',
              '| --- | --- | --- | --- | --- |']
    for call in metrics['llm_calls']:
        lines.append(f"| {call['agent']} step {call['agent_step']} | {show(call['model'])} | {call['retry']} | "
                     f"{call['status']} | {show(call['duration_ms'])} |")
    lines += ['', '| Component | Status | Duration ms |', '| --- | --- | --- |']
    for span in metrics['spans']:
        lines.append(f"| {span['component']} | {span['status']} | {show(span['duration_ms'])} |")
    lines += ['', '[Machine-readable metrics](metrics.json)', '']
    return '\n'.join(lines)
