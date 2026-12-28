"""Fill the remaining phase-2 catalog gaps in the local database.

``data/catalog_gap_review.json`` holds every value with its source and one of
VERIFIED, ESTIMATED or UNKNOWN. This script reuses the preview, audit file and
local-only guard of ``apply_catalog_quality.py``. No LLM is called.
"""
import argparse
from copy import deepcopy
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'backend')]

from scripts.apply_catalog_quality import (  # noqa: E402
    EMBEDDED, EMBEDDING, VISIT, base_rate, evidence, free_estimate, headline, hotel_policies, published, run, tariff,
)

REVIEW = ROOT / 'data/catalog_gap_review.json'
GROUPS = ('visit', 'food', 'hotel', 'metadata', 'location')
COHORT = 'phase2b_source_review'
DINING = {'restaurant', 'local_food'}


def priced(entry, review):
    """Build a complete price from one reviewed source range."""
    low, high, status = (entry[key] for key in ('min_vnd', 'max_vnd', 'price_status'))
    sources, note = entry['source_urls'], entry['note']
    rate = base_rate(low, high, entry['unit'], entry['service_scope'], status, sources, note,
                     kind=entry['kind'], confidence=entry['confidence'])
    rate['shared_cost_key'] = entry.get('shared_cost_key')
    fares = []
    if entry['unit'] == VISIT:
        fares = [tariff(low, high, status, 'everyone' if entry.get('everyone') else 'adult', entry, sources, note)]
        fares += [tariff(child['min_vnd'], child['max_vnd'], 'ESTIMATED_FREE' if child['max_vnd'] == 0 else status,
                         'child', child, sources, note) for child in entry['children']]
    budget = published(rate, review, route='MATCH_SOURCE_TARIFF' if fares else 'DIRECT', tariffs=fares, cohort=COHORT)
    budget['resolution']['shared_cost_key_candidate'] = entry.get('shared_cost_key')
    return headline({'currency': 'VND', 'agent_c_budget': budget,
                     'review': evidence(review, sources, entry['kind'], note)})


def room_profile(entry, price, review):
    """Describe one hotel with the five reviewed fields; the nightly price stays an estimate."""
    nightly = ((price or {}).get('hotel_budget') or {}).get('nightly_cost_vnd')
    return {'room_type': entry['room_type'],
            'nightly_price_vnd': {'amount': nightly, 'status': 'ESTIMATED' if nightly else 'UNKNOWN'},
            **{key: entry[key] for key in ('max_occupancy', 'check_in_out', 'child_policy', 'extra_bed', 'rooms',
                                           'source_urls')},
            'reviewed_on': review['reviewed_on']}


def plan_gaps(group, rows, review):
    """Return ({place_id: changed columns}, []) for one group without touching the database."""
    changes = {}

    def change(entry, **values):
        row = rows.get(entry['place_id'])
        if row is None or row['name'] != entry['name']:
            raise RuntimeError(f"Reviewed place is missing or renamed: {entry['place_id']}")
        merged = {**changes.get(entry['place_id'], {}), **values}
        changes[entry['place_id']] = {key: value for key, value in merged.items() if row[key] != value}

    if group in {'visit', 'food'}:
        for entry in review['prices']:
            if (rows[entry['place_id']]['primary_taxonomy'] in DINING) == (group == 'food'):
                change(entry, price=priced(entry, review))
    if group == 'visit':
        for entry in review['free_estimates']:
            current = rows[entry['place_id']]['price'] or {}
            cohort = (current.get('agent_c_budget') or {}).get('audit_cohort')
            if current.get('price_status') in {None, 'UNKNOWN'} and cohort != 'phase2_source_review':
                if estimate := free_estimate(entry, rows[entry['place_id']], rows, review):
                    change(entry, price=estimate)
    if group == 'food':
        for entry in review['meals']:
            values = {key: entry[key] for key in ('supported_meals', 'dish_types') if key in entry}
            if 'supported_meals' in entry:
                values['meal_service_evidence'] = {
                    'producer': COHORT, 'version': 1, 'meal_basis': 'published_hours_review',
                    'reviewed_on': review['reviewed_on'], 'source_urls': entry['source_urls'], 'note': entry['note'],
                    'externally_verified': False}
            change(entry, **values)
    if group == 'hotel':
        prices = {entry['place_id']: entry for entry in review['hotel_prices']}
        for entry in review['hotel_profiles']:
            price = deepcopy(rows[entry['place_id']]['price']) or {}
            if not price.get('hotel_budget') and entry['place_id'] in prices:
                price = deepcopy(prices[entry['place_id']]['price'])
            if not price.get('hotel_budget'):
                # No sourced rate: Agent C and the place card must both read this hotel as unpriced.
                price['price_status'] = 'UNKNOWN'
            price['room_profile'] = room_profile(entry, price, review)
            change(entry, price=hotel_policies(price) if price.get('hotel_budget') else price)
    if group == 'metadata':
        for entry in review['details']:
            values = {key: entry[key] for key in ('rating', 'user_rating_count') if key in entry}
            if 'weekly_schedule' in entry:
                values['opening_hours'] = {'timezone': 'Asia/Ho_Chi_Minh', 'special_hours': [],
                                           'weekly_schedule': entry['weekly_schedule']}
            change(entry, **values)
    if group == 'location':
        for entry in review['locations']:
            change(entry, latitude=entry['latitude'], longitude=entry['longitude'],
                   **({'address': entry['address']} if 'address' in entry else {}))
        for entry in review['addresses']:
            change(entry, address=entry['address'])
    changes = {key: value for key, value in changes.items() if value}
    for value in changes.values():
        if EMBEDDED & set(value):
            value.update(dict.fromkeys(EMBEDDING))
    return changes, []


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('group', choices=[*GROUPS, 'all'])
    parser.add_argument('--apply', action='store_true')
    arguments = parser.parse_args()
    from scripts.agent_b_qwen_local import target_engine
    target, reviewed = target_engine(), json.loads(REVIEW.read_text(encoding='utf8'))
    for name in GROUPS if arguments.group == 'all' else (arguments.group,):
        print(json.dumps(run(target, name, apply=arguments.apply, review=reviewed, planner=plan_gaps,
                             prefix='gaps-'), ensure_ascii=False))
