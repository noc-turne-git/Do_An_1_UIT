"""Applicability of the reviewed catalog's planning rates."""
from datetime import date

from .contracts import Unit

# Schema 1 stores guards as prose. Automatic applicability is limited to the
# reviewed publication until the catalog can publish machine-readable guards.
REVIEWED_DATASET = "f10a599ba56bde0e469c7fc8f4c0295165ddbc7ff86cb5b1fe3fa59af27069bc"
PUBLIC_ACCESS = {
    "public_park_or_lakeside",
    "open_nature_access", "open_village_walk", "public_beach_access", "public_market_walk",
    "public_street_or_view", "worship_site_public_access", "showroom_visit",
}
STANDARD_ADULT = {
    "admission", "basic_activity_per_person", "basic_heritage_admission", "basic_park_admission",
    "hot_spring_basic_pool", "main_dish_meal", "managed_nature_admission", "museum_admission",
    "scenic_garden_admission", "shared_dish_meal", "shared_seafood_meal", "show_seat", "snack_per_person",
    "theme_park_day_pass", "water_park_day_pass",
}
FOOD_SCOPES = {
    "main_dish_meal", "assembled_shared_dish_meal", "buffet_meal", "shared_dish_meal", "shared_seafood_meal",
    "cafe_visit", "snack_serving", "snack_per_person",
}
PUBLIC_SCENARIOS = {"beach_access_by_entrance"}
ADULT_SCENARIOS = {"island_ferry_round_trip"}
TOUR_SCOPES = {
    "guided_tour", "shared_bay_itinerary", "shared_boat_experience", "shared_day_cruise", "shared_island_tour",
}
# These fees cover the same listed venues for a single visit. A product key
# for an optional route, conditional combo or different fare is not enough.
SINGLE_VISIT_PASSES = {
    "hue_citadel_admission", "hoa_lu_ancient_capital", "da_lat_robin_round_trip",
    "hon_thom_cable_car_aquatopia", "cu_lao_cham_access", "ta_cu_gate",
    "sa_pa_suoi_vang_thac_tinh_yeu",
}
NAMED_CRUISE_ROUTES = {"ha_long_route_1", "ha_long_route_2", "ha_long_route_3"}

# These records give concrete reasons why the standard fare cannot be inferred
# from party composition alone, including multiple routes or special eligibility.
SERVICE_DETAILS_REQUIRED = {
    "curated-ha_long-3d6be98fc1d5",  # Access to Núi Bài Thơ
    "curated-nha_trang-028b710076ae",  # Restricted access to Bình Ba
    "est-nha_trang-e30f893e0180",  # Access to Mũi Đôi
    "candidate-sa_pa-63383b3c3f14",  # Long trek to Núi Ngũ Chỉ Sơn
    "curated-ninh_binh-d14e7dc0e164", "curated-ninh_binh-ba1943c0eefc",  # Tràng An height and route
    "est-ninh_binh-f770a98ed96b",  # Walking or boat at Động Thiên Hà
    "curated-nha_trang-dd0462a20293",  # Seasonal/restricted Hòn Nội access
}
UNRESOLVED_EVIDENCE = {
    "gen-can_tho-c1d2e3f4a519", "candidate-da_lat-1ef5a50cbf8f", "curated-da_lat-52cde734b779",
    "curated-da_nang-71f66d24d591", "curated-ha_noi-13621835ccd4", "curated-ha_noi-5ed3ad258a13",
    "gen-ha_noi-d1e2f3a4b505", "curated-hoi_an-296c30a2264c", "curated-nha_trang-1aeda15f3cf6",
    "curated-nha_trang-60d2935d173f", "curated-nha_trang-621d985e7ab0", "candidate-ninh_binh-d689faead27d",
    "curated-ninh_binh-45d310a0e2d7", "gen-phu_quoc-b1c2d3e4f516", "candidate-sa_pa-bbc8f0c85178",
}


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
    """Return (warning, blocker) for an audited planning scenario."""
    rate, policy, trip = published.default_rate, published.resolution, selection.trip
    scope = rate.service_scope
    if published.dataset_sha256 != REVIEWED_DATASET or not trip:
        return None, "published_conditions_required"
    if place_id in UNRESOLVED_EVIDENCE:
        return None, "published_identity_or_evidence_unresolved"
    if place_id in SERVICE_DETAILS_REQUIRED:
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
    if scope in STANDARD_ADULT and rate.price_status == "ESTIMATED" and policy.route == "LLM_ESTIMATE_IF_NEEDED":
        return "published_standard_adult_estimate", None
    if scope in ADULT_SCENARIOS and unit == Unit.ROUND_TRIP and not required:
        return "published_round_trip_scenario_estimate", None
    if scope == "shared_day_cruise" and unit == Unit.TOUR and policy.route == "MATCH_PRODUCT" and not required:
        if not any(end - start >= 240 for start, end in trip.activity_windows):
            return None, "published_tour_outside_trip_window"
        return "published_day_cruise_scenario_estimate", None
    if scope == "show_seat" and policy.route == "DIRECT":
        return "published_seat_range_estimate", None
    if place_id in {"seed-ha_noi-den-ngoc-son", "curated-ninh_binh-f29b094a160a",
                    "curated-da_lat-e64eff4b6e6c", "curated-phu_quoc-19d8bed2b452",
                    "curated-phu_quoc-37ca29ff436c", "curated-can_tho-65ae84e95204"}:
        if place_id == "curated-can_tho-65ae84e95204" and not any(
            start <= 300 and end >= 420 for start, end in trip.activity_windows
        ):
            return None, "published_tour_outside_trip_window"
        return "published_standard_adult_estimate", None
    return None, "published_service_details_required"


def estimated_pass_context(published, selection, product, party_size, required):
    trip = selection.trip
    named_cruise = product in NAMED_CRUISE_ROUTES and selection.service_scope == product
    if (published.dataset_sha256 != REVIEWED_DATASET or (product not in SINGLE_VISIT_PASSES and not named_cruise)
            or not trip or len(trip.dates) != 1 or trip.dates[0] is None or not party_size
            or (product != "hue_citadel_admission" and (not trip.adults or trip.children != 0))):
        return None
    if required and product not in {"hue_citadel_admission", "hoa_lu_ancient_capital"} and not selection.service_scope:
        return None
    return trip


def estimated_pass_key(published, selection, product, party_size, required):
    trip = estimated_pass_context(published, selection, product, party_size, required)
    if trip is None or (product == "hue_citadel_admission" and citadel_child_fare(published, trip) is None):
        return None
    return f"estimate:{product}:{trip.dates[0]}:{party_size}"


def missing_eligible_ages(trip, minimum, maximum):
    return (trip.children is not None and len(trip.children_ages) < trip.children
            and all(minimum <= age <= maximum for age in trip.children_ages))


def citadel_age_required(published, selection, product, party_size, required):
    if product != "hue_citadel_admission":
        return False
    trip = estimated_pass_context(published, selection, product, party_size, required)
    return (trip is not None and trip.adults is not None and missing_eligible_ages(trip, 7, 12)
            and "trẻ 7–12 tuổi 40.000 VND theo biểu" in published.default_rate.conditions)


def citadel_child_fare(published, trip):
    if trip.adults and trip.children == 0:
        return 0
    if (not trip.children or len(trip.children_ages) != trip.children
            or not all(7 <= age <= 12 for age in trip.children_ages)):
        return None
    # In schema 1 the child fare is preserved in the audited source guard.
    if "trẻ 7–12 tuổi 40.000 VND theo biểu" in published.default_rate.conditions:
        return 40000
    return None


def uses_reviewed_child_age_tariff(published, place_id):
    return published.dataset_sha256 == REVIEWED_DATASET and place_id == "curated-ha_long-616120fea2a1"


def reviewed_child_tariff_counts(rates, trip):
    return match_tariff_audiences(rates, {"Vé người lớn": trip.adults,
                                         "Vé trẻ 7–16 tuổi hoặc học sinh phổ thông theo biểu phí": trip.children})


def tariff_counts(published, place_id, selection):
    """Return applicable tariff index/count pairs for the reviewed published rules."""
    trip = selection.trip
    if published.dataset_sha256 != REVIEWED_DATASET or not trip or not trip.party_size:
        return None
    rates = published.resolution.conditional_rates
    if uses_reviewed_child_age_tariff(published, place_id):
        if len(trip.children_ages) != trip.children or not all(7 <= age <= 16 for age in trip.children_ages):
            return None
        return reviewed_child_tariff_counts(rates, trip)
    if place_id == "candidate-hoi_an-ee2941c9c1a5" and trip.adults and trip.children == 0:
        return match_tariff_audiences(rates, {
            "Vé vào cổng người lớn, tách thuyết minh và hoạt động bổ sung": trip.adults,
        })
    return None


def match_tariff_audiences(rates, audiences):
    counts = {}
    for label, count in audiences.items():
        if not count:
            continue
        options = [index for index, rate in enumerate(rates)
                   if isinstance(rate.get("conditions"), list) and label in rate["conditions"]]
        if len(options) != 1 or options[0] in counts:
            return None
        counts[options[0]] = count
    return counts


def monument_applicable(published, selection):
    # Catalog evidence names a tariff effective from 10 August 2026. The
    # exact participating monument(s) must still be selected explicitly.
    trip = selection.trip
    return (trip is None or published.dataset_sha256 != REVIEWED_DATASET
            or bool(trip.dates) and all(day is not None and day >= date(2026, 8, 10) for day in trip.dates))
