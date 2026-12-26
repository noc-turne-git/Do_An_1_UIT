"""Serialize explicit offline judge annotations; does not infer scores from outputs."""
import json
from pathlib import Path
from evals.v1.artifacts import BOOLEAN, RATES, read_review, review_template, write_json

BASE = Path(__file__).resolve().parent
ROOT = BASE.parents[3]
DATASET = json.loads((BASE / 'dataset.json').read_text(encoding='utf-8'))
ANNOTATIONS = json.loads((BASE / 'manual_annotations.json').read_text(encoding='utf-8'))
count = 0
for scenario in DATASET['scenarios']:
    for index, expected in enumerate(scenario['turns'], 1):
        key = f"{scenario['id']}/{expected['id']}"
        if key not in ANNOTATIONS:
            continue
        annotation = ANNOTATIONS[key]
        folder = ROOT / 'evals/v1/trace' / scenario['slug'] / BASE.name / f'turn_{index:02d}'
        assert (folder / 'response.json').exists(), key
        meta = json.loads((folder / 'turn.json').read_text(encoding='utf-8'))
        review = review_template(expected)
        review.update(reviewer='Codex offline judge', scenario_id=scenario['id'], turn_id=expected['id'],
                      conversation_id=meta['conversation_id'], run_id=meta['run_id'],
                      method='Manual evidence review against frozen revision 6 rubric; no runtime output edits.')
        review['findings'] = annotation.get('findings', [])
        review['checks'] = {}
        for metric in BOOLEAN:
            value, reason, sequences = annotation[metric]
            entry = review['metrics'][metric]
            entry.update(applicable=value is not None, value=value, reason=reason,
                         evidence=['response.json:assistant.content'] +
                         [f'raw/events.jsonl#sequence={seq}' for seq in sequences])
        orch = expected['orchestrator_expected']
        branch = annotation.get('tool_path_index', 0)
        args_checks = [text for tool in orch['tool_paths'][branch] for text in tool['required_args']]
        args_checks += orch.get('required_decision', [])
        for metric, checks in [
            ('required_args_pass_rate', args_checks),
            ('required_content_pass_rate', expected['agent_output_expected']['required_content']),
            ('judge_pass_rate', expected['agent_output_expected'].get('judge_checks', [])),
        ]:
            values, reason, sequences = annotation[metric]
            assert len(values) == len(checks), (key, metric, len(values), len(checks))
            assert all(v is None or type(v) is bool for v in values)
            evidence = ['response.json:assistant.content'] + [f'raw/events.jsonl#sequence={seq}' for seq in sequences]
            review['checks'][metric] = [dict(check_id=f'{metric}:{i}', check=text, value=value,
                                            reason=reason, evidence=evidence)
                                       for i, (text, value) in enumerate(zip(checks, values), 1)]
            rubric = expected['agent_output_expected'].get('itinerary_judge_rubric')
            if metric == 'judge_pass_rate' and rubric:
                for check, criterion in zip(review['checks'][metric], rubric['criteria']):
                    check.update(check_id=criterion['id'], artifact_id=None,
                                 applicability_reason=reason, not_applicable=annotation.get('judge_not_applicable', False))
                    detail = annotation.get('criterion_reviews', {}).get(criterion['id'])
                    if detail:
                        assert detail['value'] == check['value']
                        check.update(detail)
            measured = [v for v in values if v is not None]
            entry = review['metrics'][metric]
            entry.update(applicable=True if measured else (None if checks and not annotation.get('judge_not_applicable') else False),
                         passed=sum(measured) if measured else None,
                         total=len(measured) if measured else None, reason=reason, evidence=evidence)
        write_json(folder / 'review.json', review)
        read_review(folder / 'review.json')
        count += 1
print(f'Validated {count} offline reviews')
