import pytest

from app.services.travel_preferences import (LegacyReviewRequired, PreferenceConflict, inventory,
                                             inventory_revision, mutate, patch_profile, retrieval_items)


def add(raw, path, value):
    return mutate(raw, action='add', path=path, value=value, expected_revision=inventory_revision(raw))[0]


def test_other_and_sibling_cas_and_recreate():
    raw = {'places': {'wishlist': ['Huế']}, 'travelStyle': {'companions': ['Solo']}}
    raw = add(raw, 'travelStyle.splurges', {'option': 'Other', 'text': 'Tea'})
    raw = add(raw, 'travelStyle.splurges', 'Stay')
    items = inventory(raw)['items']
    tea = next(item for item in items if isinstance(item['value'], dict))
    stay = next(item for item in items if item['value'] == 'Stay')
    raw, _ = mutate(raw, action='update', path=tea['path'], value={'option': 'Other', 'text': 'Coffee'},
                    item_id=tea['id'], expected_revision=tea['revision'])
    raw, _ = mutate(raw, action='delete', path=stay['path'], item_id=stay['id'], expected_revision=stay['revision'])
    raw = add(raw, stay['path'], 'Stay')
    with pytest.raises(PreferenceConflict):
        mutate(raw, action='delete', path=stay['path'], item_id=stay['id'], expected_revision=stay['revision'])
    assert raw['places'] == {'wishlist': ['Huế']}
    assert raw['travelStyle'] == {'companions': ['Solo'], 'splurges': ['Other', 'Stay'], 'other': 'Coffee'}


def test_next_trip_update_and_delete():
    raw = add({}, 'nextTrip', {'hasTrip': True, 'destination': 'Huế', 'adults': 2})
    item = inventory(raw)['items'][0]
    raw, _ = mutate(raw, action='update', path='nextTrip', value={'destinations': ['Hội An']},
                    item_id=item['id'], expected_revision=item['revision'])
    assert raw['nextTrip'] == {'hasTrip': True, 'destination': 'Hội An', 'destinations': ['Hội An'], 'adults': 2}
    item = inventory(raw)['items'][0]
    raw, _ = mutate(raw, action='update', path='nextTrip', value={'hasTrip': False},
                    item_id=item['id'], expected_revision=item['revision'])
    assert raw['nextTrip'] == {'hasTrip': False}


def test_profile_patch_preserves_data_and_legacy():
    raw = {'places': {'visited': ['Huế']}, 'travelStyle': {'companions': ['Solo'], 'budget': '$ On a budget'},
           'personalizationMemories': {'Food': []}}
    patched = patch_profile(raw, {'travelStyle': {'budget': '$$$ Upscale'}}, expected_revision=inventory_revision(raw))
    assert patched['travelStyle']['companions'] == ['Solo']
    assert patched['places'] == raw['places']
    assert patched['personalizationMemories'] == raw['personalizationMemories']
    with pytest.raises(ValueError):
        patch_profile(patched, {'_travel_preferences': {}})
    with pytest.raises(PreferenceConflict):
        patch_profile(patched, {'travelStyle': {'budget': '$$ Sensibly priced'}}, expected_revision=inventory_revision(raw))


def test_sibling_path_adds_and_overlay_review():
    from app.services.travel_preferences import path_revision, resolve_overlay
    raw = {'travelStyle': {'companions': ['Solo']}, 'personalizationMemories': {'Travel party': []},
           'places': {'wishlist': ['Huế']}}
    raw = resolve_overlay(raw, group='Travel party', selected={}, expected_revision=inventory_revision(raw))
    assert raw['travelStyle']['companions'] == []
    assert raw['places'] == {'wishlist': ['Huế']}
    revision = path_revision(raw, 'foodPreferences.restaurants')
    raw = add(raw, 'wrappingUp.activities', 'Shopping')
    raw, _ = mutate(raw, action='add', path='foodPreferences.restaurants', value='Coffee shops', expected_revision=revision)
    assert raw['wrappingUp']['activities'] == ['Shopping']
    assert raw['foodPreferences']['restaurants'] == ['Coffee shops']


def test_confirmed_addition_does_not_activate_other_legacy_values():
    path = 'foodPreferences.restaurants'
    raw = {'personalizationMemories': {'Food': ['Dietary restrictions: Vegan'], 'Budget': []},
           'foodPreferences': {'restaurants': ['Coffee shops'], 'dietaryRestrictions': ['Vegan']},
           'travelStyle': {'budget': '$ On a budget'}}
    updated = add(raw, path, 'Local street food')
    assert updated['personalizationMemories'] == raw['personalizationMemories']
    assert updated['foodPreferences'] == {'restaurants': ['Coffee shops', 'Local street food'],
                                          'dietaryRestrictions': ['Vegan']}
    item, = inventory(updated)['items']
    assert item['value'] == 'Local street food'
    assert retrieval_items(updated, [path]) == [item]
    edited, _ = mutate(updated, action='update', path=path, value='Food trucks',
                       item_id=item['id'], expected_revision=item['revision'])
    item, = inventory(edited)['items']
    assert item['value'] == 'Food trucks'
    deleted, _ = mutate(edited, action='delete', path=path, item_id=item['id'], expected_revision=item['revision'])
    assert deleted['foodPreferences'] == raw['foodPreferences']
    with pytest.raises(LegacyReviewRequired):
        add(updated, 'travelStyle.budget', '$$$ Upscale')
