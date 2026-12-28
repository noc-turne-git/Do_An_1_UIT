"""Classify visit places into experience types without calling an LLM.

The default run is read-only. ``--apply`` writes changed rows in one transaction
and saves an audit with the previous values. NULL means unknown.
"""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'backend'), str(ROOT)]
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from shared.experience_types import classify

REVIEW = ROOT / 'data/experience_type_review.json'
PRODUCER, VERSION = 'backfill_experience_types', 1
EXCLUDED = ('restaurant', 'local_food', 'hotel')


def reviewed_entries():
    review = json.loads(REVIEW.read_text(encoding='utf8'))
    return {(entry['place_id'], entry['name']): entry['experience_type'] for entry in review['entries']}, review['reviewed_on']


def annotation(row, reviewed, reviewed_on):
    """Return (type or None, evidence). A renamed place no longer matches its review."""
    kind, basis, rule = classify(row['name'], row['primary_taxonomy'])
    kind = kind.value if kind else None
    evidence = {'producer': PRODUCER, 'version': VERSION, 'basis': basis, 'catalog_name': row['name'],
                'externally_verified': False}
    if override := reviewed.get((row['place_id'], row['name'])):
        kind = override
        evidence.update(basis='catalog_review', reviewed_on=reviewed_on)
    elif rule:
        evidence['rule'] = rule
    return kind, evidence


def plan(rows):
    reviewed, reviewed_on = reviewed_entries()
    changes, counts = [], Counter()
    for row in rows:
        previous = row['experience_evidence'] or {}
        if previous and previous.get('producer') != PRODUCER:
            counts['preserved_external'] += 1
            continue
        kind, evidence = annotation(row, reviewed, reviewed_on)
        counts[kind or 'unknown'] += 1
        if (row['experience_type'], row['experience_evidence']) != (kind, evidence):
            changes.append({'place_id': row['place_id'], 'area_id': row['area_id'], 'name': row['name'],
                            'before': {'experience_type': row['experience_type'],
                                       'experience_evidence': row['experience_evidence']},
                            'after': {'experience_type': kind, 'experience_evidence': evidence}})
    return changes, counts


def engine_for(target):
    from scripts.agent_b_qwen_local import remote_settings, target_engine
    if target == 'local':
        return target_engine()
    url = make_url(remote_settings().database_url.get_secret_value()).set(drivername='postgresql+psycopg')
    return create_engine(url, connect_args={'connect_timeout': 10})


def backfill(engine, *, apply=False, output=ROOT / 'logs/experience-types'):
    with engine.begin() as db:
        # Poolers may drop startup options, so set the mode inside the transaction.
        db.execute(text('SET TRANSACTION READ WRITE' if apply else 'SET TRANSACTION READ ONLY'))
        db.execute(text("SET LOCAL statement_timeout = '30s'"))
        rows = [dict(row) for row in db.execute(text(f'''
            SELECT place_id, name, area_id, primary_taxonomy, experience_type, experience_evidence FROM public.places
            WHERE primary_taxonomy <> ALL(:excluded) ORDER BY place_id {'FOR UPDATE' if apply else ''}'''),
            {'excluded': list(EXCLUDED)}).mappings()]
        changes, counts = plan(rows)
        payload = json.dumps({'applied': apply, 'counts': counts, 'changes': changes}, ensure_ascii=False, indent=1)
        output.mkdir(parents=True, exist_ok=True)
        path = output / f"{'applied' if apply else 'preview'}-{sha256(payload.encode()).hexdigest()[:12]}.json"
        path.write_text(payload, encoding='utf8')
        if apply and changes:
            updated = db.execute(text('''
                UPDATE public.places AS p SET experience_type = v.kind, experience_evidence = v.evidence
                FROM jsonb_to_recordset(CAST(:rows AS jsonb)) AS v(place_id text, kind text, evidence jsonb)
                WHERE p.place_id = v.place_id'''), {'rows': json.dumps([
                    {'place_id': c['place_id'], 'kind': c['after']['experience_type'],
                     'evidence': c['after']['experience_evidence']} for c in changes])}).rowcount
            if updated != len(changes):
                raise RuntimeError(f'Expected {len(changes)} updates, got {updated}')
    return {'applied': apply, 'places': len(rows), 'changes': len(changes), 'counts': dict(counts), 'audit': str(path)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--target', choices=['remote', 'local'], required=True)
    parser.add_argument('--apply', action='store_true')
    arguments = parser.parse_args()
    print(json.dumps(backfill(engine_for(arguments.target), apply=arguments.apply), ensure_ascii=False))
