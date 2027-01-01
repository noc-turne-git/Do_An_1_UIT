"""Apply the reviewed phase-2 catalog corrections to the local database.

``data/catalog_quality_review.json`` holds every value with its source. The
default run is a preview. ``--apply`` writes one group in one transaction and
saves the previous values. No LLM is called and Supabase is never written.
"""
import argparse
from collections import Counter
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'backend')]

REVIEW = ROOT / 'data/catalog_quality_review.json'
GROUPS = ('visit', 'food', 'hotel', 'metadata', 'routing')
JSON_COLUMNS = {'price', 'opening_hours', 'visit_duration', 'meal_service_evidence', 'photos'}
VISIT = 'VND_PER_PERSON_VISIT'
AGE_AND_HEIGHT = ('min_age', 'max_age', 'min_height_cm', 'max_height_cm')
# embed_places.py builds its text from these columns and refreshes rows whose embedding is NULL.
EMBEDDED = {'name', 'types', 'primary_taxonomy', 'taxonomy_tags', 'address', 'description'}
EMBEDDING = ('embedding', 'embedding_model', 'embedding_hash', 'embedded_at')
OPEN_TICKET = ('worship_site_public_access', 'public_market_walk', 'public_mall_access', 'public_park_or_lakeside',
               'public_street_or_view')


def evidence(review, sources, level, note=None):
    return {'reviewed_on': review['reviewed_on'], 'reviewer': review['reviewer'], 'source_urls': sources,
            'evidence_level': level, **({'note': note} if note else {})}


def headline(price):
    """Mirror Agent C's default rate in the bounds that the map shows."""
    rate = (price.get('agent_c_budget') or {}).get('default_rate')
    if not rate:
        return price
    low, high, status = rate['min_vnd'], rate['max_vnd'], rate['price_status']
    if high is None or status == 'UNKNOWN':
        shown = 'UNKNOWN'
        low = high = None
    elif high == 0:
        shown = 'VERIFIED_FREE' if status == 'VERIFIED_FREE' else 'ESTIMATED_FREE'
    else:
        shown = 'ESTIMATED'
    return {**price, 'min': low, 'max': high, 'price_status': shown}


def tariff(low, high, status, group, bounds, sources, note):
    audience = {'group': group, **{key: bounds[key] for key in AGE_AND_HEIGHT if bounds.get(key) is not None}}
    return {'min_vnd': low, 'max_vnd': high, 'currency': 'VND', 'unit': VISIT, 'price_status': status,
            'conditions': [note], 'source_urls': sources, 'basis': 'PUBLISHED_TARIFF', 'audience': audience}


def with_fare(price, entry, review):
    """Store the reviewed adult and child fares with structured age or height limits."""
    price = deepcopy(price)
    budget = price['agent_c_budget']
    rate, resolution, adult = budget['default_rate'], budget['resolution'], entry['adult']
    sources, note = entry['source_urls'], entry.get('note') or 'Giá theo đối tượng trong nguồn đã duyệt'
    for key in ('unit', 'service_scope', 'shared_cost_key'):
        if key in entry:
            rate[key] = entry[key]
    if 'shared_cost_key' in entry:
        resolution['shared_cost_key_candidate'] = entry['shared_cost_key']
    if entry.get('clear_calculation'):
        resolution['calculation'] = {}
    if (rate['min_vnd'], rate['max_vnd'], rate['price_status']) != tuple(
            adult[key] for key in ('min_vnd', 'max_vnd', 'price_status')):
        rate.update({key: adult[key] for key in ('min_vnd', 'max_vnd', 'price_status')},
                    source_urls=sources, reason=note, conditions=note, confidence='MEDIUM',
                    evidence_type='PUBLISHED_TARIFF_REVIEW')
    group = 'everyone' if entry.get('everyone') else 'adult'
    child_status = 'ESTIMATED' if adult['price_status'] in {'ESTIMATED', 'ESTIMATED_FREE'} else adult['price_status']
    fares = [tariff(adult['min_vnd'], adult['max_vnd'], adult['price_status'], group, adult, sources, note)]
    fares += [tariff(child['min_vnd'], child['max_vnd'], 'ESTIMATED_FREE' if child['max_vnd'] == 0 else child_status,
                     'child', child, sources, note) for child in entry['children']]
    # Fares without an audience keep their evidence; Agent C cannot apply them automatically.
    kept = [item for item in resolution['conditional_rates'] if not item.get('audience')]
    resolution.update(conditional_rates=fares + kept, route='MATCH_SOURCE_TARIFF', target_unit=VISIT)
    price['review'] = evidence(review, sources, 'PUBLISHED_TARIFF', note)
    return price


def published(rate, review, *, route='DIRECT', tariffs=(), cohort='phase2_source_review'):
    payload = {'default_rate': rate, 'resolution': {
        'route': route, 'llm_estimation_policy': 'NEVER', 'shared_cost_key_candidate': None,
        'reported_scope': rate['service_scope'], 'target_unit': rate['unit'], 'note': rate['reason'],
        'conditional_rates': list(tariffs), 'calculation': {}, 'normalized_conditions': [rate['conditions']],
        'normalized_source_urls': rate['source_urls'], 'review_source_urls': rate['source_urls'],
        'same_place_sample_conditions': []}}
    digest = sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return {'schema_version': 1, 'dataset_sha256': digest, 'normalization_version': 'phase2-review-20261228-v1',
            'snapshot_as_of': review['reviewed_on'], 'audit_cohort': cohort, **payload}


def base_rate(low, high, unit, scope, status, sources, note, *, kind, confidence):
    return {'min_vnd': low, 'max_vnd': high, 'currency': 'VND', 'unit': unit, 'service_scope': scope,
            'price_status': status, 'confidence': confidence, 'evidence_type': kind, 'source_urls': sources,
            'references': [], 'reason': note, 'conditions': note, 'requires_conditions': False,
            'shared_cost_key': None, 'catalog_warning': 'catalog_reference_needs_reconfirmation'}


def free_estimate(entry, row, rows, review):
    """Estimate open access from sourced free places with the same taxonomy in the area."""
    peers = [other for other in rows.values() if other['area_id'] == row['area_id']
             and other['primary_taxonomy'] == row['primary_taxonomy'] and other['place_id'] != row['place_id']
             and ((other['price'] or {}).get('agent_c_budget') or {}).get('default_rate', {}).get('max_vnd') == 0]
    sources = list(dict.fromkeys(url for other in peers
                                 for url in other['price']['agent_c_budget']['default_rate']['source_urls']))[:3]
    if not sources or entry['service_scope'] not in OPEN_TICKET:
        return None
    note = ('Ước tính không thu vé theo các điểm công cộng cùng loại trong khu vực. '
            'Chưa có nguồn riêng cho địa điểm này; không gồm công đức, gửi xe và mua sắm.')
    fare = tariff(0, 0, 'ESTIMATED_FREE', 'everyone', {}, sources, note)
    rate = base_rate(0, 0, VISIT, entry['service_scope'], 'ESTIMATED_FREE', sources, note,
                     kind='COMPARABLE_PLACES_ESTIMATE', confidence='LOW')
    return {'min': 0, 'max': 0, 'currency': 'VND', 'price_status': 'ESTIMATED_FREE',
            'agent_c_budget': published(rate, review, route='MATCH_SOURCE_TARIFF', tariffs=[fare]),
            'review': evidence(review, sources, 'COMPARABLE_PLACES')}


def hours(open_at, close_at):
    return {'timezone': 'Asia/Ho_Chi_Minh', 'special_hours': [], 'weekly_schedule': [
        {'open': open_at, 'close': close_at, 'weekday': day, 'is_closed': False} for day in range(1, 8)]}


def meal_evidence(entry, review):
    return {'producer': 'phase2_source_review', 'version': 1, 'meal_basis': 'published_hours_review',
            'reviewed_on': review['reviewed_on'], 'source_urls': entry['source_urls'], 'note': entry['note'],
            'externally_verified': False}


def new_venue(entry, review):
    price = entry['price']
    rate = base_rate(price['min_vnd'], price['max_vnd'], 'VND_PER_PERSON_MEAL', 'main_dish_meal', 'ESTIMATED',
                     price['source_urls'], price['note'], kind=price['kind'],
                     confidence='MEDIUM' if price['kind'] == 'VENUE_REFERENCE' else 'LOW')
    minutes = entry['visit_minutes']
    return {
        'place_id': entry['place_id'], 'name': entry['name'], 'area_id': entry['area_id'], 'category': 'local_food',
        'types': ['restaurant', 'food'], 'primary_taxonomy': 'local_food', 'taxonomy_tags': ['local_food'],
        'business_status': 'OPERATIONAL', 'latitude': entry['latitude'], 'longitude': entry['longitude'],
        'address': entry['address'], 'timezone': 'Asia/Ho_Chi_Minh', 'source': entry['source'],
        'opening_hours': hours(*entry['hours']), 'opening_hours_verified': False,
        'visit_duration': {'source': 'estimated', 'min_minutes': minutes[0], 'typical_minutes': minutes[1],
                           'max_minutes': minutes[2], 'reason': 'Ước lượng theo loại món, chưa xác minh tại quán.'},
        'description': entry['description'], 'supported_meals': entry['supported_meals'],
        'dish_types': entry['dish_types'],
        'meal_service_evidence': {**meal_evidence(entry, review), 'coordinate_basis': entry['coordinate_basis']},
        'price': {'min': price['min_vnd'], 'max': price['max_vnd'], 'currency': 'VND', 'price_status': 'ESTIMATED',
                  'agent_c_budget': published(rate, review),
                  'review': evidence(review, price['source_urls'], price['kind'], price['note'])}}


def hotel_policies(price):
    """State what the stored room rate does not say, so UNKNOWN is never read as zero or free."""
    budget = price['hotel_budget']
    service, profile = budget.get('breakfast_service') or {}, price.get('room_profile') or {}
    child = profile.get('child_policy') or {}
    included = {True: 'INCLUDED', False: 'NOT_INCLUDED'}
    return {**price, 'hotel_budget': {**budget, 'policy_status': {
        'tax': included.get(budget.get('tax_included'), 'UNKNOWN'),
        'breakfast': included.get(budget.get('breakfast_included'), service.get('policy') or 'UNKNOWN'),
        'occupancy': ('PUBLISHED' if 'PUBLISHED' in (budget.get('reference_room_type') or '') else 'ASSUMED'),
        # PARTIAL: the source accepts children but does not state the fee.
        'child_policy': ('UNKNOWN' if child.get('status', 'UNKNOWN') == 'UNKNOWN'
                         else 'PARTIAL' if child.get('free_stay_max_age') is None else 'PUBLISHED'),
        'extra_bed': profile.get('extra_bed') or 'UNKNOWN',
        'check_in': (budget.get('check_in_policy') or {}).get('status') or 'UNKNOWN'}}}


def plan(group, rows, review):
    """Return ({place_id: changed columns}, [new rows]) without touching the database."""
    changes, created = {}, []

    def change(place_id, name=None, **values):
        row = rows.get(place_id)
        if row is None or (name and row['name'] != name):
            raise RuntimeError(f'Reviewed place is missing or renamed: {place_id}')
        merged = {**changes.get(place_id, {}), **values}
        changes[place_id] = {key: value for key, value in merged.items() if row[key] != value}

    def price_of(place_id):
        return changes.get(place_id, {}).get('price', rows[place_id]['price'])

    if group == 'visit':
        for entry in review['fares']:
            change(entry['place_id'], entry['name'], price=with_fare(price_of(entry['place_id']), entry, review))
        for entry in review['free_estimates']:
            current = rows[entry['place_id']]['price'] or {}
            if current.get('price_status') in {None, 'UNKNOWN'} or (
                    (current.get('agent_c_budget') or {}).get('audit_cohort') == 'phase2_source_review'):
                if estimate := free_estimate(entry, rows[entry['place_id']], rows, review):
                    change(entry['place_id'], entry['name'], price=estimate)
        for entry in review['statuses']:
            change(entry['place_id'], entry['name'], business_status=entry['business_status'])
    if group == 'food':
        for entry in review['meals']:
            change(entry['place_id'], entry['name'], opening_hours=hours(*entry['hours']),
                   supported_meals=entry['supported_meals'], meal_service_evidence=meal_evidence(entry, review))
        created = [new_venue(entry, review) for entry in review['new_venues'] if entry['place_id'] not in rows]
    if group in {'visit', 'food'}:
        for row in rows.values():
            dining = row['primary_taxonomy'] in {'restaurant', 'local_food'}
            if row['primary_taxonomy'] != 'hotel' and dining == (group == 'food') and price_of(row['place_id']):
                change(row['place_id'], price=headline(price_of(row['place_id'])))
    if group == 'hotel':
        for entry in review['hotels']:
            if (rows[entry['place_id']]['price'] or {}).get('hotel_budget') is None:
                change(entry['place_id'], entry['name'], price=entry['price'])
        for row in rows.values():
            if row['primary_taxonomy'] == 'hotel' and (price_of(row['place_id']) or {}).get('hotel_budget'):
                change(row['place_id'], price=hotel_policies(price_of(row['place_id'])))
    if group == 'metadata':
        for entry in review['reclassified']:
            change(entry['place_id'], entry['name'], **entry['columns'])
    if group == 'routing':
        for entry in review['locations']:
            change(entry['place_id'], entry['name'], latitude=entry['latitude'], longitude=entry['longitude'])
        for place_id, entry in json.loads((ROOT / 'data/road_access.json').read_text(encoding='utf8')).items():
            if place_id in rows:
                change(place_id, routing_latitude=entry['latitude'], routing_longitude=entry['longitude'],
                       routing_label=entry['label'])
                # The visit starts and ends at the access point, so it covers the ride from there.
                if minutes := entry.get('visit_minutes'):
                    change(place_id, visit_duration={
                        'source': 'estimated', 'min_minutes': minutes, 'typical_minutes': minutes,
                        'max_minutes': minutes, 'confidence': .6, 'reason': entry['visit_note'],
                        **({'includes_cable_car': True} if entry.get('visit_includes_cable_car') else {})})
    changes = {key: value for key, value in changes.items() if value}
    for value in changes.values():
        if EMBEDDED & set(value):
            value.update(dict.fromkeys(EMBEDDING))
    return changes, created


def bind(row):
    return {key: json.dumps(value, ensure_ascii=False) if key in JSON_COLUMNS and value is not None else value
            for key, value in row.items()}


def run(engine, group, *, apply=False, output=ROOT / 'logs/catalog-quality', review=None, planner=None,
        prefix=''):
    from sqlalchemy import text
    from scripts.agent_b_qwen_local import guard_target
    guard_target(engine.url)
    review = review or json.loads(REVIEW.read_text(encoding='utf8'))
    cast = {key: f'CAST(:{key} AS jsonb)' for key in JSON_COLUMNS}
    with engine.begin() as db:
        db.execute(text('SET TRANSACTION READ WRITE' if apply else 'SET TRANSACTION READ ONLY'))
        rows = {row['place_id']: dict(row) for row in db.execute(text(f'''
            SELECT place_id, name, area_id, category, types, primary_taxonomy, taxonomy_tags, business_status, latitude,
                   longitude, opening_hours, visit_duration, price, supported_meals, dish_types, meal_service_evidence, experience_type,
                   routing_latitude, routing_longitude, routing_label, address,
                   CAST(rating AS float8) AS rating, user_rating_count
            FROM public.places WHERE area_id IS NOT NULL ORDER BY place_id {'FOR UPDATE' if apply else ''}''')).mappings()}
        changes, created = (planner or plan)(group, rows, review)
        audit = {'group': group, 'applied': apply, 'created': [row['place_id'] for row in created],
                 'changes': [{'place_id': key, 'name': rows[key]['name'], 'after': value,
                              'before': {column: rows[key][column] for column in value if column not in EMBEDDING}}
                             for key, value in changes.items()]}
        payload = json.dumps(audit, ensure_ascii=False, indent=1, default=str)
        output.mkdir(parents=True, exist_ok=True)
        path = output / f"{prefix}{group}-{'applied' if apply else 'preview'}-{sha256(payload.encode()).hexdigest()[:12]}.json"
        path.write_text(payload, encoding='utf8')
        if apply:
            for place_id, values in changes.items():
                assignments = ', '.join(f"{key} = {cast.get(key, f':{key}')}" for key in values)
                db.execute(text(f'UPDATE public.places SET {assignments} WHERE place_id = :id'),
                           {**bind(values), 'id': place_id})
            for row in created:
                db.execute(text(f"INSERT INTO public.places ({', '.join(row)}) VALUES "
                                f"({', '.join(cast.get(key, f':{key}') for key in row)})"), bind(row))
    columns = Counter(column for value in changes.values() for column in value)
    return {'group': group, 'applied': apply, 'changed': len(changes), 'created': len(created),
            'columns': dict(columns), 'audit': str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else str(path)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('group', choices=[*GROUPS, 'all'])
    parser.add_argument('--apply', action='store_true')
    arguments = parser.parse_args()
    from scripts.agent_b_qwen_local import target_engine
    target = target_engine()
    for name in GROUPS if arguments.group == 'all' else (arguments.group,):
        print(json.dumps(run(target, name, apply=arguments.apply), ensure_ascii=False))
