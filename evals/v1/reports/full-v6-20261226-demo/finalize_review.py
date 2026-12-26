"""Build supplementary accounting from finalized native metrics without changing raw traces."""
import copy
import csv
import io
import json
import statistics
from pathlib import Path
from evals.v1.artifacts import PERFORMANCE, TOKENS, METRICS, QUALITY, numeric_metrics, number, render_report, strict_sum, write_json

BASE = Path(__file__).resolve().parent
ROOT = BASE.parents[3]
report = json.loads((BASE / 'report.json').read_text(encoding='utf-8'))
manifest = json.loads((BASE / 'manifest.json').read_text(encoding='utf-8'))
reviewed = copy.deepcopy(report)
accounting = []
for turn in reviewed['turns']:
    folder = ROOT / 'evals/v1' / turn['trace_path']
    native = json.loads((folder / 'raw/metrics.json').read_text(encoding='utf-8'))
    events = [json.loads(line) for line in (folder / 'raw/events.jsonl').read_text(encoding='utf-8').splitlines()]
    assert native['finalized'] and native['run_id'] == turn['run_id']
    trailing = [event for event in events if event['sequence'] > native['last_sequence']]
    # This annotation accepts only the inert outer span after finalized HTTP accounting.
    assert all(event['event_type'] == 'span' and event['step'] == 'user_turn'
               and event['phase'] == 'completed' for event in trailing), turn['run_id']
    terminal = next(event for event in events if event['sequence'] == native['last_sequence'])
    assert terminal['event_type'] == 'http.turn' and terminal['phase'] == 'completed'
    turn['metrics'] = numeric_metrics(native)
    accounting.append(dict(scenario_id=turn['scenario_id'], turn_id=turn['turn_id'], run_id=turn['run_id'],
        finalized_sequence=native['last_sequence'], final_event_sequence=max(e['sequence'] for e in events),
        ignored_outer_span_sequences=[e['sequence'] for e in trailing],
        evidence=[f"{turn['trace_path']}/raw/metrics.json", f"{turn['trace_path']}/raw/events.jsonl#sequence={native['last_sequence']}"],
        metrics=turn['metrics']))
for scenario in reviewed['scenarios']:
    turns = [turn for turn in reviewed['turns'] if turn['scenario_id'] == scenario['scenario_id']]
    for metric in PERFORMANCE + TOKENS:
        measured = sum(number(turn['metrics'].get(metric)) for turn in turns)
        scenario['metrics'][metric] = dict(value=strict_sum(turn['metrics'].get(metric) for turn in turns),
                                         measured=measured, applicable=len(turns), missing=len(turns)-measured)
for metric in PERFORMANCE + TOKENS:
    values = [s['metrics'][metric]['value'] for s in reviewed['scenarios'] if number(s['metrics'][metric]['value'])]
    reviewed['dataset']['metrics'][metric] = dict(value=statistics.median(values) if values else None,
        measured=len(values), applicable=len(reviewed['scenarios']), missing=len(reviewed['scenarios'])-len(values))
reviewed['accounting_method'] = 'Finalized native metrics, accepting only trailing completed user_turn span; runtime and raw outputs unchanged.'
write_json(BASE / 'accounting_review.json', dict(method=reviewed['accounting_method'], turns=accounting))
write_json(BASE / 'reviewed_report.json', reviewed)
md = render_report(manifest, reviewed['scenarios'], reviewed['dataset'])
md = md.replace('report.csv', 'reviewed_report.csv').replace('report.json', 'reviewed_report.json')
md += '\n## Offline accounting review\n\n'
md += ('Bản bổ sung dùng đúng số đo native đã finalized. Bộ xuất chuẩn từ chối số đo vì có outer span '
       '`user_turn completed` ghi sau `http.turn completed`; đã kiểm tra không có LLM/tool/DB activity '
       'phát sinh sau mốc finalized. Không sửa metrics hoặc raw trace gốc. Xem [accounting evidence](accounting_review.json).\n\n')
md += 'Đánh giá chất lượng: xem `review.json` từng lượt; bằng chứng lưu sequence và output gốc. Không có tổng điểm chung.\n'
(BASE / 'reviewed_report.md').write_text(md, encoding='utf-8')
stream = io.StringIO(newline='')
writer = csv.DictWriter(stream, fieldnames=['scenario_id', 'executed_turns', 'planned_turns', *METRICS])
writer.writeheader()
for row in [*reviewed['scenarios'], reviewed['dataset']]:
    writer.writerow({**{k:row[k] for k in ['scenario_id','executed_turns','planned_turns']},
                     **{metric:row['metrics'][metric]['value'] for metric in METRICS}})
(BASE / 'reviewed_report.csv').write_text(stream.getvalue(), encoding='utf-8-sig')
print(json.dumps(reviewed['dataset'], ensure_ascii=False))
