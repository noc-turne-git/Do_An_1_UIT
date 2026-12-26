"""Offline evidence viewer for this batch; performs no grading or runtime writes."""
import argparse
import json
import subprocess
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
ROOT = BASE.parents[3]
parser = argparse.ArgumentParser()
parser.add_argument('scenarios', nargs='*')
parser.add_argument('--from-turn', type=int, default=1)
args = parser.parse_args()
dataset = json.loads((BASE / 'dataset.json').read_text(encoding='utf-8'))
def compact_display(value):
    if isinstance(value, list):
        return [compact_display(item) for item in value]
    if isinstance(value, dict):
        return {key: ({'coordinate_count':len(item), 'full_evidence':'raw payload'}
                      if key == 'geometry' and isinstance(item, list) else compact_display(item))
                for key, item in value.items()}
    return value
for scenario in dataset['scenarios']:
    if args.scenarios and scenario['id'] not in args.scenarios:
        continue
    for index, expected in enumerate(scenario['turns'], 1):
        if index < args.from_turn:
            continue
        folder = ROOT / 'evals/v1/trace' / scenario['slug'] / BASE.name / f'turn_{index:02d}'
        if not (folder / 'response.json').exists() or not (folder / 'stages.json').exists():
            continue
        meta = json.loads((folder / 'turn.json').read_text(encoding='utf-8'))
        summary = folder / 'native_summary.md'
        if not summary.exists():
            with summary.open('w', encoding='utf-8') as stream:
                subprocess.run([sys.executable, '-X', 'utf8', '-B', '-m', 'ai.trace_view',
                                '--run-id', meta['run_id'], '--mode', 'summary'],
                               cwd=ROOT, stdout=stream, check=True)
        stages = json.loads((folder / 'stages.json').read_text(encoding='utf-8'))
        response = json.loads((folder / 'response.json').read_text(encoding='utf-8'))
        print(f"\n### {scenario['id']}/{expected['id']} run={meta['run_id']}")
        print('USER:', expected['user'])
        print('EXPECTED:', json.dumps({
            'orchestration': expected['orchestrator_expected'],
            'content': expected['agent_output_expected']['required_content'],
            'judge': expected['agent_output_expected'].get('judge_checks')
                if not expected['agent_output_expected'].get('itinerary_judge_rubric')
                else 'accepted_itinerary_quality_v1',
            'clarification': expected['agent_output_expected']['clarification_expected'],
        }, ensure_ascii=False))
        print('RESPONSE:', json.dumps({k: response.get(k) for k in
            ['error_code', 'tool_status', 'workflow_status', 'planning_outcome', 'questions',
             'itinerary_id', 'saved_itinerary_id']}, ensure_ascii=False))
        print('ASSISTANT:', (response.get('assistant') or {}).get('content'))
        for event in stages['stages']:
            kind = event['event_type']
            if kind == 'llm.response':
                out = event.get('output') or {}
                print('SEQ', event['sequence'], kind, json.dumps({k:out.get(k) for k in
                    ['agent', 'kind', 'tool_calls', 'output', 'pending_fields']}, ensure_ascii=False))
            elif ('validation' in kind or kind in ['response.route', 'agent.tool', 'tool.execution']
                  or (event.get('error') and kind not in ['chat.result', 'chat.response'])):
                out = event.get('output')
                if kind == 'agent.tool':
                    out = {k:(out or {}).get(k) for k in ['tool_name', 'output', 'argument_issues']}
                elif kind in ['llm.output_validation', 'workflow.validation'] and event['phase'] == 'succeeded':
                    out = {'validated':True}
                print('SEQ', event['sequence'], kind, event['phase'],
                      json.dumps({'output':compact_display(out), 'error':event.get('error')}, ensure_ascii=False))
        print('TRACE_NOTES:', stages['notes'])
