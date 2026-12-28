"""Saved preferences offered by the place search question."""
from unittest.mock import MagicMock

from app.services.chat_preference_suggestions import INTEREST_PATHS, ChatPreferenceSuggestions
from shared.travel_preferences import INTEREST_LABELS, PATHS


def interests(raw):
    service = ChatPreferenceSuggestions(MagicMock(), 'user', None, enabled=True, place_agent=None)
    service.source = lambda: raw
    return service.search_interests()


def test_every_saved_interest_is_offered_and_food_is_grouped():
    options = interests({'wrappingUp': {'activities': ['Outdoors', 'Shopping', 'Other'], 'other': 'Chụp hình'},
                         'foodPreferences': {'restaurants': ['Local street food', 'Bakeries', 'Coffee shops']}})
    assert [option.label for option in options] == [
        'Hoạt động ngoài trời', 'Mua sắm', 'Chụp hình', 'Ăn uống (Ẩm thực đường phố, Tiệm bánh, Quán cà phê)']
    assert [option.categories for option in options] == [[], ['shopping_market'], [], ['local_food', 'cafe']]
    assert len({option.id for option in options}) == 4


def test_food_tastes_are_separate_without_activities_and_disabled_memory_offers_nothing():
    options = interests({'foodPreferences': {'restaurants': ['Bakeries', 'Coffee shops']}})
    assert [option.label for option in options] == ['Tiệm bánh', 'Quán cà phê']
    assert interests(None) == []


def test_every_choice_has_a_vietnamese_label():
    assert {choice for path in INTEREST_PATHS for choice in PATHS[path].choices} - {'Other'} == set(INTEREST_LABELS)
