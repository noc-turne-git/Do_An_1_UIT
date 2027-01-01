"""Applicability of published planning rates to one trip.

Generic service scopes live here. Everything tied to one venue or ticket comes from
``price_rules``.
"""
from collections import Counter
from datetime import date

from .contracts import FareLine, Unit
from .price_rules import price_rules
from .price_validation import TariffAudience

PUBLIC_ACCESS = {
    "public_park_or_lakeside",
    "open_nature_access", "open_village_walk", "public_beach", "public_beach_access", "public_market_walk",
    "public_street_or_view", "public_walk", "worship_site_public_access", "showroom_visit",
}
# The default rate of these scopes is the basic adult ticket or serving.
STANDARD_ADULT = {
    "admission", "basic_activity_per_person", "basic_heritage_admission", "basic_park_admission",
    "bird_site_admission", "cable_car_and_park", "cafe_visit", "hot_spring_basic_pool",
    "hue_citadel_shared_admission", "main_dish_meal", "managed_beach_admission", "managed_nature_admission",
    "museum_admission", "orchard_basic_visit", "round_trip_cable_car", "scenic_garden_admission",
    "shared_dish_meal", "shared_seafood_meal", "show_seat", "snack_per_person", "snack_serving",
    "theme_park_day_pass", "water_park_day_pass",
}
KNOWN_FARES = {"ESTIMATED", "VERIFIED_PRICE", "DOCUMENTED_PRICE"}
STANDARD_ROUTES = {"LLM_ESTIMATE_IF_NEEDED", "MATCH_PRODUCT", "RESOLVE_PARENT_PASS"}
FOOD_SCOPES = {
    "main_dish_meal", "assembled_shared_dish_meal", "buffet_meal", "shared_dish_meal", "shared_seafood_meal",
    "cafe_visit", "snack_serving", "snack_per_person",
}
PUBLIC_SCENARIOS = {"beach_access_by_entrance"}
ADULT_SCENARIOS = {"island_ferry_round_trip"}
TOUR_SCOPES = {
    "guided_tour", "shared_bay_itinerary", "shared_boat_experience", "shared_day_cruise", "shared_island_tour",
}
SHARED_SCOPES = TOUR_SCOPES | {"island_round_trip_and_admission", "boat_and_admission"}


def unit_for_service(scope, source, comparison):
    if source == Unit.TOUR:
        return comparison == Unit.VISIT and scope in TOUR_SCOPES
    if source == Unit.ROUND_TRIP:
        return comparison == Unit.VISIT and scope in {"island_ferry_round_trip", "round_trip_cable_car"}
    if source == Unit.MONUMENT:
        return comparison == Unit.VISIT and scope == "hoi_an_pay_per_monument"
    if source == Unit.BOAT_TRIP:
        return comparison == Unit.VISIT and scope in {"private_hand_rowed_boat_cost_share", "shared_boat_experience"}
    if source == Unit.ROOM_NIGHT:
        return comparison == Unit.NIGHT and scope == "lodging_night"
    return source == Unit.GROUP_VISIT and comparison == Unit.VISIT


def standard_planning_rate(published, place_id, selection, unit, required):
    """Return (warning, blocker) for a planning scenario of the default service."""
    rate, policy, trip = published.default_rate, published.resolution, selection.trip
    scope = rate.service_scope
    if not trip:
        return None, "published_conditions_required"
    rule = price_rules().place(place_id, published)
    if rule.block == "unresolved_evidence":
        return None, "published_identity_or_evidence_unresolved"
    if rule.block == "restricted_access":
        return None, "published_service_details_required"
    if scope in PUBLIC_ACCESS and rate.price_status in {"ESTIMATED_FREE", "VERIFIED_FREE"}:
        if required and scope in {"public_street_or_view", "showroom_visit"} and not selection.service_scope:
            return None, "published_service_scope_required"
        return "published_standard_scope_estimate", None
    if scope in PUBLIC_SCENARIOS and rate.price_status == "ESTIMATED" and not required:
        return "published_access_scenario_estimate", None
    # Food has no child tariff: guests pay the adult price or, below five, nothing.
    if not trip.adults or trip.children is None or (trip.children and scope not in FOOD_SCOPES):
        return None, "published_audience_details_required"
    if scope in {"shared_dish_meal", "shared_seafood_meal"}:
        diners = selection.calculation_inputs.get("actual_attendees", trip.party_size)
        if type(diners) is not int or diners < 1 or not trip.party_size or diners > trip.party_size:
            return None, "published_diner_count_required"
    if rule.required_window and not any(
            start <= rule.required_window[0] and end >= rule.required_window[1]
            for start, end in trip.activity_windows):
        return None, "published_tour_outside_trip_window"
    if scope in PUBLIC_ACCESS and rate.price_status in KNOWN_FARES:
        return "published_standard_scope_estimate", None
    if rule.standard_estimate:
        return "published_standard_adult_estimate", None
    if scope in ADULT_SCENARIOS and unit == Unit.ROUND_TRIP and not required:
        return "published_round_trip_scenario_estimate", None
    if scope == "shared_day_cruise" and unit == Unit.TOUR and policy.route == "MATCH_PRODUCT" and not required:
        if not any(end - start >= 240 for start, end in trip.activity_windows):
            return None, "published_tour_outside_trip_window"
        return "published_day_cruise_scenario_estimate", None
    if scope == "show_seat" and policy.route == "DIRECT":
        return "published_seat_range_estimate", None
    if (rate.shared_cost_key or policy.shared_cost_key_candidate) in price_rules().products and scope in SHARED_SCOPES:
        return "published_tour_scenario_estimate", None
    direct = policy.route == "DIRECT" and scope == "admission"
    if scope in STANDARD_ADULT and rate.price_status in KNOWN_FARES and (direct or policy.route in STANDARD_ROUTES):
        return "published_standard_adult_estimate", None
    return None, "published_service_details_required"


def shared_ticket_fares(published, product, trip):
    """Fare lines of one shared ticket for a party with children, or the fact that is still missing."""
    rate = published.default_rate
    if not trip or not trip.adults or trip.children is None:
        return None, "published_audience_details_required"
    if not trip.children:
        return None, None
    fares = price_rules().child_fares(product, published)
    if not fares:
        return None, "published_audience_details_required"
    if needs_child_ages([fare.audience for fare in fares], trip):
        return None, "published_child_ages_required"
    lines = [FareLine(audience="adult", count=trip.adults, unit_min=rate.min_vnd, unit_max=rate.max_vnd)]
    charged = Counter()
    for age, height in children_facts(trip):
        matches = [fare for fare in fares if fits(fare.audience, age, height)]
        if len(matches) != 1:
            return None, "published_audience_details_required"
        charged[matches[0].fare_vnd] += 1
    return (*lines, *(FareLine(audience="child", count=count, unit_min=fare, unit_max=fare)
                      for fare, count in charged.items())), None


def children_facts(trip):
    """Pair each child's age and height. A partial list is unusable, so it reads as unknown."""
    count = trip.children or 0
    ages = trip.children_ages if len(trip.children_ages) == count else (None,) * count
    heights = trip.children_heights_cm if len(trip.children_heights_cm) == count else (None,) * count
    return list(zip(ages, heights, strict=True))


def fits(audience, age, height):
    """Whether known facts put this child in the tariff. Missing facts never do."""
    by_age = audience.min_age is not None or audience.max_age is not None
    by_height = audience.min_height_cm is not None or audience.max_height_cm is not None
    if audience.group == "everyone" and not (by_age or by_height):
        return True
    if not (by_age or by_height) or (by_age and age is None) or (by_height and height is None):
        return False
    return ((not by_age or (audience.min_age or 0) <= age <= (120 if audience.max_age is None else audience.max_age))
            and (not by_height or (audience.min_height_cm or 0) <= height
                 < (999 if audience.max_height_cm is None else audience.max_height_cm)))


def needs_child_ages(audiences, trip):
    """Another age can settle the fare: some are unknown and every known one has a fare."""
    aged = [item for item in audiences if item.min_age is not None or item.max_age is not None]
    return bool(aged and trip.children and len(trip.children_ages) < trip.children
                and all(any(fits(item, age, None) for item in aged) for age in trip.children_ages))


def rate_audiences(published, place_id):
    """Structured audience of each tariff, from the catalog or the reviewed labels."""
    labels = {item.label: item.audience for item in price_rules().place(place_id, published).audiences}
    result = {}
    for index, rate in enumerate(published.resolution.conditional_rates):
        if rate.get("audience"):
            result[index] = TariffAudience.model_validate(rate["audience"])
        elif found := [labels[text] for text in rate.get("conditions") or () if text in labels]:
            result[index] = found[0]
    return result


def audience_tariff_counts(audiences, trip):
    """Match every traveler to exactly one tariff, or return None to keep the adult-fare estimate."""
    if not trip.adults or trip.children is None:
        return None
    adults = [index for index, audience in audiences.items() if audience.group in {"adult", "everyone"}]
    if len(adults) != 1:
        return None
    counts = {adults[0]: trip.adults}
    for age, height in children_facts(trip):
        fares = [index for index, audience in audiences.items() if fits(audience, age, height)]
        if len(fares) != 1:
            return None
        counts[fares[0]] = counts.get(fares[0], 0) + 1
    return counts


def tariff_counts(published, place_id, trip):
    """Applicable tariff index and count pairs, plus whether a child age is still missing."""
    audiences = rate_audiences(published, place_id)
    if not audiences or not trip or not trip.party_size:
        return None, False
    counts = audience_tariff_counts(audiences, trip)
    return counts, counts is None and needs_child_ages(audiences.values(), trip)


def day_fare(published, place_id, dates):
    """Adult range over the day types this trip covers. An undated trip covers all of them."""
    rules = price_rules()
    fares = {fare.day_type: fare for fare in rules.place(place_id, published).day_fares}
    if not fares:
        return None
    kinds = {rules.day_type(day) for day in dates} if dates and None not in dates else set(fares)
    if not kinds <= fares.keys():
        return None
    chosen = [fares[kind] for kind in kinds]
    return min(fare.adult_min_vnd for fare in chosen), max(fare.adult_max_vnd for fare in chosen)


def monument_applicable(published, selection):
    # Catalog evidence names a tariff effective from 10 August 2026. The
    # exact participating monument(s) must still be selected explicitly.
    trip = selection.trip
    return (trip is None or not price_rules().reviewed(published)
            or bool(trip.dates) and all(day is not None and day >= date(2026, 8, 10) for day in trip.dates))
