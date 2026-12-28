"""Measure catalog completeness, Agent C readability and scheduling eligibility. Read-only.

``measure`` saves a snapshot of the local catalog and its metrics in a folder;
``compare`` prints two such folders side by side. It runs the real price and
opening-hour readers, but no LLM and no solver.
"""
import argparse
from collections import Counter, defaultdict
from datetime import date, timedelta
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'backend')]

START = date(2027, 1, 8)
MEALS = ('breakfast', 'lunch', 'dinner')
ISLANDS = {'curated-nha_trang-1aeda15f3cf6', 'curated-nha_trang-2226658bbb8d', 'curated-nha_trang-621d985e7ab0',
           'curated-nha_trang-b2ac695cdbef'}
VERIFIED = {'VERIFIED_PRICE', 'DOCUMENTED_PRICE', 'VERIFIED_FREE'}


def snapshot(engine):
    from sqlalchemy import text
    with engine.connect() as db:
        db.execute(text('SET TRANSACTION READ ONLY'))
        return [dict(row) for row in db.execute(text('''
            SELECT place_id, name, area_id, category, COALESCE(types, '{}') AS types, primary_taxonomy,
                   COALESCE(taxonomy_tags, '{}') AS taxonomy_tags, business_status, rating, user_rating_count,
                   latitude, longitude, opening_hours, visit_duration, price, supported_meals, dish_types,
                   routing_latitude, routing_longitude, routing_label, experience_type
            FROM public.places WHERE area_id IS NOT NULL ORDER BY place_id''')).mappings()]


def rate_of(row):
    return ((row['price'] or {}).get('agent_c_budget') or {}).get('default_rate') or {}


def meal_slots(row):
    """Return the meals whose policy window fits the venue's hours on any day of a three-day trip."""
    from ai.agents.recommendation.availability import longest_overlap
    from ai.planning.meal_requirements import MEAL_POLICY
    from shared.contracts import OpeningHours
    if not (row['opening_hours'] or {}).get('weekly_schedule'):
        return list(row['supported_meals'] or ())  # Unknown hours stay usable, with a warning.
    hours = OpeningHours.model_validate(row['opening_hours'])
    days = [(START + timedelta(days=offset)).isoweekday() for offset in range(3)]
    return [meal for meal in row['supported_meals'] or () if any(longest_overlap(
        hours, day, MEAL_POLICY[meal].start, MEAL_POLICY[meal].end) >= MEAL_POLICY[meal].duration_minutes
        for day in days)]


def evaluate(rows, metadata):
    from ai.agents.budget.price_rules import price_rules
    from ai.agents.budget.contracts import CatalogPrice
    from ai.agents.budget.quote import quote_place
    from ai.schemas.cost_tools import CostParty
    parties = {'adults': CostParty(adults=2, children=0, source='user'),
               'family': CostParty(adults=2, children=2, children_ages=[8, 10], source='user')}
    areas, totals, reasons = defaultdict(Counter), defaultdict(Counter), Counter()
    for row in rows:
        kind = ('hotel' if row['primary_taxonomy'] == 'hotel' else
                'food' if row['primary_taxonomy'] in {'restaurant', 'local_food'} else 'visit')
        rate, price = rate_of(row), row['price'] or {}
        record = CatalogPrice.model_validate({key: row[key] for key in (
            'place_id', 'name', 'area_id', 'primary_taxonomy', 'category', 'types', 'taxonomy_tags', 'price')})
        quotes = {label: quote_place(record, metadata.get(row['place_id']), party, nights=2, visit_date=START)
                  for label, party in parties.items()}
        item, shared = quotes['adults']
        reason = ('closed' if row['business_status'] in {'CLOSED_TEMPORARILY', 'CLOSED_PERMANENTLY'} else
                  'boat_transit' if kind == 'visit' and price_rules().needs_boat(
                      row['place_id'], scope=rate.get('service_scope'), product=shared or rate.get('shared_cost_key'),
                      types=row['types'], visit_minutes=(row['visit_duration'] or {}).get('typical_minutes')) else
                  'shared_ticket' if item.missing == 'shared_ticket' else
                  f'price:{item.missing}' if item.status != 'PRICED' else
                  'island_without_pier' if row['routing_label'] is None and (
                      'island' in row['types'] or row['place_id'] in ISLANDS) else None)
        slots = meal_slots(row) if kind == 'food' else []
        if kind == 'food' and reason is None and not slots:
            reason = 'no_meal_slot'
        lo, hi = rate.get('min_vnd'), rate.get('max_vnd')
        facts = {
            'total': True, 'price_known': item.unit_max is not None or item.status == 'PRICED' or price.get('max') is not None,
            'price_with_evidence': rate.get('price_status') in VERIFIED,
            'price_map_mismatch': bool(rate) and hi is not None and (price.get('min'), price.get('max')) != (lo, hi),
            'child_fare_structured': any((tariff.get('audience') or {}).get('group') in {'child', 'everyone'} for tariff in
                (price.get('agent_c_budget') or {}).get('resolution', {}).get('conditional_rates', [])),
            'rating': row['rating'] is not None, 'hours': bool((row['opening_hours'] or {}).get('weekly_schedule')),
            'duration': bool(row['visit_duration']), 'experience_type': row['experience_type'] is not None,
            'supported_meals': row['supported_meals'] is not None, 'dish_types': bool(row['dish_types']),
            'agent_c_reads_2_adults': item.status == 'PRICED',
            'agent_c_reads_family': quotes['family'][0].status == 'PRICED',
            'schedulable': reason is None, **{meal: reason is None and meal in slots for meal in MEALS},
        }
        for scope in (areas[f"{row['area_id']}/{kind}"], totals[kind]):
            scope.update({key: int(value) for key, value in facts.items()})
        if reason:
            reasons[f'{kind}:{reason}'] += 1
    return {'totals': totals, 'areas': areas, 'excluded': reasons}


def measure(folder):
    from app.services.budget import build_budget_agent
    from scripts.agent_b_qwen_local import target_engine, trial_settings
    engine = target_engine()
    rows = snapshot(engine)
    result = evaluate(rows, build_budget_agent(trial_settings(), engine=engine).metadata.rows)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / 'snapshot.json').write_text(json.dumps(rows, ensure_ascii=False, default=str), encoding='utf8')
    (folder / 'quality.json').write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding='utf8')
    return result


def show(before, after):
    for kind in ('visit', 'food', 'hotel'):
        print(f'== {kind}')
        for key in before['totals'][kind] | after['totals'][kind]:
            pair = before['totals'][kind].get(key, 0), after['totals'][kind].get(key, 0)
            if any(pair):
                print(f'{key:24} {pair[0]:5} -> {pair[1]:5}')
    print('== excluded')
    for key in sorted(before['excluded'] | after['excluded']):
        print(f"{key:36} {before['excluded'].get(key, 0):4} -> {after['excluded'].get(key, 0):4}")
    print('== schedulable by area')
    for key in sorted(before['areas']):
        old, new = before['areas'][key], after['areas'][key]
        line = f"{key:20} {old['schedulable']:3}/{old['total']:<3} -> {new['schedulable']:3}/{new['total']:<3}"
        print(line + (f"  breakfast {old['breakfast']} -> {new['breakfast']}" if key.endswith('food') else ''))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['measure', 'compare'])
    parser.add_argument('folder', type=Path)
    parser.add_argument('other', type=Path, nargs='?')
    arguments = parser.parse_args()
    if arguments.action == 'measure':
        result = measure(arguments.folder)
        show(result, result)
    else:
        if arguments.other is None:
            parser.error('compare needs two folders')
        show(*(json.loads((path / 'quality.json').read_text(encoding='utf8'))
               for path in (arguments.folder, arguments.other)))


if __name__ == '__main__':
    main()
