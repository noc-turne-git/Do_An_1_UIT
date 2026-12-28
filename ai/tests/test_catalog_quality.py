"""Reviewed catalog corrections: structured fares, evidence and an idempotent local-only apply."""
import json
from copy import deepcopy

import pytest
from pydantic import ValidationError

from ai.agents.budget.contracts import PublishedPrice, Unit
from ai.agents.budget.price_validation import TariffAudience
from scripts.apply_catalog_quality import REVIEW, ROOT, free_estimate, headline, hotel_policies, new_venue, plan, run, with_fare
from shared.taxonomy import CANONICAL_IDS
from test_budget_prices import published_payload
from test_budget_published_conditions import resolve, trip

DATA = json.loads(REVIEW.read_text(encoding='utf8'))
SOURCES = ['https://example.test/tariff']


def entry(children=(), status='DOCUMENTED_PRICE', price=60000, **adult):
    return {'adult': {'min_vnd': price, 'max_vnd': price, 'price_status': status, **adult}, 'children': list(children),
            'source_urls': SOURCES}


def child(price, **bounds):
    return {'min_vnd': price, 'max_vnd': price, **bounds}


def priced(reviewed_entry, ages=()):
    payload = published_payload(min_vnd=60000, max_vnd=60000, unit=Unit.VISIT, service_scope='museum_admission',
                                price_status='DOCUMENTED_PRICE')
    budget = with_fare({'agent_c_budget': payload}, reviewed_entry, DATA)['agent_c_budget']
    return resolve(budget, context=trip(children=len(ages), children_ages=ages, party_size=2 + len(ages)))


@pytest.mark.parametrize('ages,total', [((), 120000), ((5,), 120000), ((8,), 150000), ((5, 8), 150000),
                                        ((14,), 180000)])
def test_each_traveler_pays_the_fare_for_their_age(ages, total):
    price = priced(entry([child(0, max_age=6), child(30000, min_age=7, max_age=12)], min_age=13), ages)
    # Agent C stores the average per traveler; multiplying by the party gives the ticket total.
    assert price.price_min * (2 + len(ages)) == price.price_max * (2 + len(ages)) == total


@pytest.mark.parametrize('children', [[child(30000, max_height_cm=120)], []])
def test_child_fare_without_a_usable_age_is_left_to_the_adult_fare_estimate(children):
    # estimate_with_adult_fare then charges the adult fare; test_child_ages.py covers that step.
    assert priced(entry(children), (8,)).price_min is None
    assert priced(entry(children)).price_max == 60000


def test_a_child_tariff_needs_a_limit_and_bounds_must_be_ordered():
    for bad in ({'group': 'child'}, {'group': 'adult', 'min_age': 9, 'max_age': 3}):
        with pytest.raises(ValidationError):
            TariffAudience.model_validate(bad)


def test_every_reviewed_value_has_a_source_and_free_child_fares_are_marked_estimated():
    for item in [*DATA['fares'], *DATA['statuses'], *DATA['meals'], *DATA['new_venues']]:
        assert item['source_urls'], item['name']
    assert all(item['source'].startswith('https://www.openstreetmap.org/') for item in DATA['locations'])
    for item in DATA['fares']:
        for fare in item['children']:
            TariffAudience.model_validate({'group': 'child', **{k: v for k, v in fare.items() if not k.endswith('vnd')}})
            assert fare['max_vnd'] <= item['adult']['max_vnd'], item['name']
    ids = [item['place_id'] for key in ('fares', 'locations', 'new_venues') for item in DATA[key]]
    assert len({(key, item['place_id']) for key in ('fares', 'locations', 'new_venues') for item in DATA[key]}) == len(ids)


@pytest.mark.parametrize('venue', DATA['new_venues'], ids=lambda venue: venue['name'])
def test_new_venues_satisfy_agent_c_and_stay_unverified(venue):
    row = new_venue(venue, DATA)
    rate = PublishedPrice.model_validate(row['price']['agent_c_budget']).default_rate
    assert rate.unit == Unit.MEAL and rate.price_status == 'ESTIMATED'
    assert not row['opening_hours_verified'] and 'rating' not in row and row['primary_taxonomy'] in CANONICAL_IDS


@pytest.mark.parametrize('low,high,status,shown', [
    (0, 0, 'ESTIMATED_FREE', (0, 0, 'ESTIMATED_FREE')), (0, 0, 'VERIFIED_FREE', (0, 0, 'VERIFIED_FREE')),
    (10, 20, 'DOCUMENTED_PRICE', (10, 20, 'ESTIMATED')), (None, None, 'UNKNOWN', (None, None, 'UNKNOWN'))])
def test_map_price_mirrors_agent_c(low, high, status, shown):
    price = headline({'min': 5, 'max': 9, 'price_status': 'ESTIMATED', 'agent_c_budget': {
        'default_rate': {'min_vnd': low, 'max_vnd': high, 'price_status': status}}})
    assert (price['min'], price['max'], price['price_status']) == shown


def test_free_estimate_needs_a_sourced_peer_in_the_same_area_and_taxonomy():
    place = {'place_id': 'a', 'area_id': 'da_lat', 'primary_taxonomy': 'temple_religious', 'price': None}
    peer = place | {'place_id': 'b', 'price': {'agent_c_budget': {'default_rate': {'max_vnd': 0, 'source_urls': SOURCES}}}}
    item = {'service_scope': 'worship_site_public_access'}
    assert free_estimate(item, place, {'a': place, 'b': peer | {'area_id': 'hue'}}, DATA) is None
    price = free_estimate(item, place, {'a': place, 'b': peer}, DATA)
    assert price['price_status'] == 'ESTIMATED_FREE' and price['review']['source_urls'] == SOURCES
    PublishedPrice.model_validate(price['agent_c_budget'])


def test_unstated_hotel_policies_are_unknown_not_free():
    status = hotel_policies({'hotel_budget': {'tax_included': None, 'reference_room_type': 'X_ASSUMPTION'}})
    assert status['hotel_budget']['policy_status'] == {
        'tax': 'UNKNOWN', 'breakfast': 'UNKNOWN', 'occupancy': 'ASSUMED', 'child_policy': 'UNKNOWN',
        'extra_bed': 'UNKNOWN', 'check_in': 'UNKNOWN'}


def test_plan_is_idempotent_resets_vectors_and_refuses_a_renamed_place():
    item = DATA['reclassified'][0]
    row = {'place_id': item['place_id'], 'name': item['name'], 'price': None, 'primary_taxonomy': 'shopping_market',
           **dict.fromkeys(set(item['columns']) - {'primary_taxonomy'})}
    review = {**DATA, 'reclassified': [item]}
    changes, _ = plan('metadata', {row['place_id']: row}, review)
    values = changes[row['place_id']]
    assert values['embedding'] is None and 'embedding_hash' in values
    updated = deepcopy(row) | values
    assert plan('metadata', {row['place_id']: updated}, review) == ({}, [])
    with pytest.raises(RuntimeError):
        plan('metadata', {row['place_id']: row | {'name': 'Khác'}}, review)


def test_apply_refuses_any_database_but_the_local_one():
    from sqlalchemy import create_engine
    with pytest.raises(RuntimeError, match='Refusing'):
        run(create_engine('postgresql+psycopg://u:p@db.example.test:5432/postgres'), 'visit', output=ROOT / 'logs')
