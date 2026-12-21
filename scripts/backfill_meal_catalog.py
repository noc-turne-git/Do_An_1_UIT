"""Persist menu annotations from catalog evidence without calling an LLM.

Null means unknown. Estimates remain explicitly labelled and retain evidence.
Only the isolated local catalog is modified by this command.
"""
import json
import sys
from hashlib import sha256
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'backend'), str(ROOT)]
from sqlalchemy import text
from shared.meal_services import MEAL_SERVICES, supported_meals
from shared.catalog_dishes import literal_dishes

REVIEW = ROOT / 'data/meal_catalog_review.json'
VERSION = 2

def annotations(row):
    if row['primary_taxonomy'] not in {'restaurant', 'local_food'}:
        return [], [], {'basis': 'non_dining_taxonomy'}
    price = row['price'] or {}
    rate = (price.get('agent_c_budget') or {}).get('default_rate') or {}
    scope = rate.get('service_scope') or price.get('scope')
    meals = supported_meals(row['place_id'], scope)
    if not meals and scope not in {'cafe_visit', 'snack_per_person'}:
        meals = None
    dishes, matches = literal_dishes(row['name'], row.get('description'))
    source = MEAL_SERVICES.get(row['place_id'])
    evidence = {
        'producer': 'backfill_meal_catalog', 'version': VERSION, 'reviewed_on': '2026-12-21',
        'meal_basis': 'reviewed_service' if source else 'service_scope_estimate',
        'source_urls': [source[1]] if source else [],
        'service_scope': scope, 'dish_basis': ('catalog_name_estimate' if any(
            item['field'] == 'name' for item in matches.values()) else 'catalog_description_statement'),
        'catalog_name': row['name'], 'catalog_description': row.get('description'),
        'dish_matches': matches, 'externally_verified': False,
    }
    description = (row.get('description') or '').lower()
    if 'phục vụ cả ngày' in description or 'phục vụ gần như cả ngày' in description:
        meals = ['breakfast', 'lunch', 'dinner']
        evidence['meal_basis'] = 'catalog_explicit_all_day_statement'
    elif 'phù hợp bữa sáng hoặc khuya' in description:
        meals = ['breakfast', 'dinner']
        evidence['meal_basis'] = 'catalog_explicit_service_statement'
    record = next((r for r in json.loads(REVIEW.read_text(encoding='utf8'))['entries']
                   if r['area_id'] == row.get('area_id') and r['name'] == row['name']), None)
    if record:
        dishes = record['dish_types']
        if 'supported_meals' in record:
            meals = record['supported_meals']
            evidence['meal_basis'] = 'web_service_review_with_catalog_estimates'
        evidence.update(dish_basis='web_menu_review', dish_source_urls=record['source_urls'],
                        review_note=record['note'], reviewed_meals=record.get('reviewed_meals', []))
    # No dish found is unknown except for a documented drinks-only service.
    if not dishes and scope in {'cafe_visit', 'snack_per_person'}:
        dishes = []
        evidence['dish_status'] = 'not_applicable_to_main_meal'
    else:
        dishes = dishes or None
        evidence['dish_status'] = 'identified' if dishes else 'unknown'
    return meals, dishes, evidence


def backfill(engine):
    from scripts.agent_b_qwen_local import guard_target
    guard_target(engine.url)
    from collections import Counter
    counts = Counter()
    folder = ROOT/'logs/meal-catalog-review'
    folder.mkdir(exist_ok=True)
    with engine.begin() as db:
        rows = list(db.execute(text('''SELECT place_id,name,description,area_id,primary_taxonomy,price,
            supported_meals,dish_types,meal_service_evidence FROM public.places
            WHERE primary_taxonomy IN ('restaurant','local_food') ORDER BY place_id''')).mappings())
        changes = []
        for row in rows:
            meals, dishes, evidence = annotations(row)
            previous = row['meal_service_evidence'] or {}
            managed = previous.get('producer') == 'backfill_meal_catalog' or previous.get('dish_basis') == 'catalog_name_estimate'
            if row['meal_service_evidence'] and not managed:
                counts['preserved_external_annotations'] += 1
                continue
            changed = (row['supported_meals'], row['dish_types'], row['meal_service_evidence']) != (meals, dishes, evidence)
            if changed:
                changes.append({'place_id': row['place_id'], 'name': row['name'],
                    'before': {k: row[k] for k in ('supported_meals','dish_types','meal_service_evidence')},
                    'after': {'supported_meals': meals, 'dish_types': dishes, 'meal_service_evidence': evidence}})
                db.execute(text('''UPDATE public.places SET supported_meals=:meals,dish_types=:dishes,
                    meal_service_evidence=CAST(:evidence AS jsonb)
                    WHERE place_id=:id'''),
                    {'id': row['place_id'], 'meals': meals, 'dishes': dishes, 'evidence': json.dumps(evidence)})
            if row['primary_taxonomy'] in {'restaurant', 'local_food'}:
                counts['dining'] += 1
                counts['meals_unknown' if meals is None else 'meals_populated'] += 1
                counts['dishes_unknown' if dishes is None else 'dishes_populated'] += 1
                counts['dishes_identified' if dishes else 'dishes_empty_or_unknown'] += 1
                counts[evidence['dish_basis']] += 1
        audit = {'counts': dict(counts), 'changes': changes}
        payload = json.dumps(audit, ensure_ascii=False, indent=2)
        digest = sha256(payload.encode()).hexdigest()[:12]
        (folder/f'changes-{digest}.json').write_text(payload,encoding='utf8')
    return dict(counts)


if __name__ == '__main__':
    from scripts.agent_b_qwen_local import target_engine, migrate_empty
    engine = target_engine()
    migrate_empty(engine)
    print(json.dumps(backfill(engine)))
