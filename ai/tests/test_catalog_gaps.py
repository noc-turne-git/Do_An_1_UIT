"""The second phase-2 batch: sourced values, UNKNOWN stays UNKNOWN, repeatable plan, local-only."""
from copy import deepcopy
import json

import pytest

from ai.agents.budget.contracts import PublishedPrice
from scripts.apply_catalog_gaps import REVIEW, ROOT, plan_gaps, priced
from scripts.apply_catalog_quality import run

DATA = json.loads(REVIEW.read_text(encoding='utf8'))
STATUSES = {'VERIFIED', 'ESTIMATED', 'UNKNOWN'}


def hotel_row(entry, price=None):
    return {'place_id': entry['place_id'], 'name': entry['name'], 'price': price, 'primary_taxonomy': 'hotel'}


def test_every_price_has_a_source_and_fits_the_agent_contract():
    for entry in DATA['prices']:
        assert entry['source_urls'] and entry['note'], entry['name']
        price = priced(entry, DATA)
        PublishedPrice.model_validate(price['agent_c_budget'])
        assert 0 <= price['min'] <= price['max']
        for child in entry['children']:
            assert {'min_age', 'max_age', 'min_height_cm', 'max_height_cm'} & set(child), entry['name']


def test_each_hotel_profile_states_five_fields_and_marks_missing_ones():
    profiles = DATA['hotel_profiles']
    assert len({entry['place_id'] for entry in profiles}) == len(profiles) == 75
    for entry in profiles:
        for key, value in (('room_type', 'name'), ('max_occupancy', 'guests'), ('check_in_out', 'check_in'),
                           ('child_policy', 'accepts_children')):
            assert entry[key]['status'] in STATUSES
            assert (entry[key]['status'] == 'UNKNOWN') == (entry[key][value] is None), (entry['name'], key)


def test_hotel_without_a_sourced_rate_stays_unpriced():
    entry = next(item for item in DATA['hotel_profiles'] if item['name'] == 'La Pente')
    changes, _ = plan_gaps('hotel', {entry['place_id']: hotel_row(entry)},
                           {**DATA, 'hotel_profiles': [entry]})
    price = changes[entry['place_id']]['price']
    assert 'hotel_budget' not in price and price['price_status'] == 'UNKNOWN'
    assert price['room_profile']['nightly_price_vnd'] == {'amount': None, 'status': 'UNKNOWN'}


def test_profile_keeps_planning_inputs_and_only_reports_published_child_policy():
    entry = next(item for item in DATA['hotel_profiles'] if item['name'] == 'First Hotel')
    budget = {'nightly_cost_vnd': 1, 'reference_occupancy': 2, 'planning_defaults': {'guests_per_room': 2}}
    row = hotel_row(entry, {'hotel_budget': budget})
    review = {**DATA, 'hotel_profiles': [entry]}
    changes, _ = plan_gaps('hotel', {entry['place_id']: row}, review)
    after = changes[entry['place_id']]['price']
    assert budget.items() <= after['hotel_budget'].items()
    assert after['hotel_budget']['policy_status']['child_policy'] == 'PUBLISHED'
    assert plan_gaps('hotel', {entry['place_id']: row | {'price': after}}, review) == ({}, [])


def test_location_plan_is_repeatable_resets_vectors_and_refuses_a_renamed_place():
    entry = next(item for item in DATA['locations'] if 'address' in item)
    row = {'place_id': entry['place_id'], 'name': entry['name'], 'latitude': 0, 'longitude': 0, 'address': None}
    review = {**DATA, 'locations': [entry], 'addresses': []}
    changes, _ = plan_gaps('location', {row['place_id']: row}, review)
    assert changes[row['place_id']]['embedding'] is None
    assert plan_gaps('location', {row['place_id']: deepcopy(row) | changes[row['place_id']]}, review) == ({}, [])
    with pytest.raises(RuntimeError):
        plan_gaps('location', {row['place_id']: row | {'name': 'Khác'}}, review)


def test_corrected_and_confirmed_locations_have_sources_and_do_not_overlap_unverified_ones():
    corrected = {item['place_id'] for item in DATA['locations']}
    confirmed, unverified = DATA['location_review']['confirmed'], set(DATA['location_review']['unverified'])
    assert all(item['source'].startswith('https://') and item['moved_km'] > 0.3 for item in DATA['locations'])
    assert all(url.startswith('https://') for url in confirmed.values())
    assert not corrected & unverified and not set(confirmed) & unverified and not corrected & set(confirmed)


def test_apply_refuses_any_database_but_the_local_one():
    from sqlalchemy import create_engine
    with pytest.raises(RuntimeError, match='Refusing'):
        run(create_engine('postgresql+psycopg://u:p@db.example.test:5432/postgres'), 'visit',
            output=ROOT / 'logs', review=DATA, planner=plan_gaps)
