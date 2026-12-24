"""Use versioned snapshots to interpret current catalog prices."""
import csv
import json
from collections import defaultdict
from functools import lru_cache
from math import ceil, floor
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import ValidationError

from ai.agents.recommendation.contracts import DINING
from ai.planning.place_references import place_key

from .contracts import Group, Price, PriceSelection, PriceStatus, PublishedPrice, Unit
from .hotel_prices import HOTEL_RATE_VERSION, read_hotel_rate
from .price_validation import CALCULATION, TARIFFS
from .published_conditions import (
    REVIEWED_DATASET, TOUR_SCOPES, UNRESOLVED_EVIDENCE, citadel_age_required, citadel_child_fare,
    estimated_pass_key, missing_eligible_ages, monument_applicable, reviewed_child_tariff_counts,
    standard_planning_rate, tariff_counts, unit_for_service, uses_reviewed_child_age_tariff,
)

MEALS = ("breakfast", "lunch", "dinner")
FOOD_ROLES = (*MEALS, "snack", "cafe")
ADMISSION_SCOPES = {
    "admission", "public_beach", "public_walk", "market_browse", "show_seat",
    "water_park_day_pass", "theme_park_day_pass", "theme_park_admission", "safari_standard_entry",
}
MEAL_SCOPES = {"main_dish_meal", "assembled_shared_dish_meal", "buffet_meal"}
CAFE_TYPES = {"cafe", "coffee_shop", "scenic_cafe", "tea_house"}
SNACK_TYPES = {"dessert_shop", "ice_cream_shop", "juice_shop"}
ACCOMMODATION_TYPES = {"lodging", "hotel", "hostel", "resort_hotel", "guest_house", "homestay", "motel", "accommodation"}
TRANSPORT_TYPES = {"transport", "transportation", "taxi", "bus_station", "train_station", "airport"}
FOOD_TYPES = set(DINING) | {"food", "meal_takeaway", "fast_food_restaurant", "food_court"}
JSON_COLUMNS = {
    "normalized_conditions_json": list, "normalized_source_urls_json": list, "conditional_rates_json": list,
    "calculation_json": dict, "source_urls_for_review_json": list, "same_place_sample_conditions_json": list,
}
ROUTES = {
    "DIRECT", "LLM_ESTIMATE_IF_NEEDED", "MATCH_PRODUCT", "MATCH_SOURCE_TARIFF",
    "CALCULATE_WITH_INPUTS", "RESOLVE_PARENT_PASS", "VERIFY_TARIFF",
}


def is_cafe(tags, name, metadata):
    normalized_name = place_key(name)
    return ((metadata and metadata["agent_c_role"] == "Cà phê") or tags & CAFE_TYPES
            or any(mark in f" {normalized_name} " for mark in (" ca phe ", " cafe ", " coffee ", " tea house ")))


def profile(category, types, name, metadata=None, *, published=None):
    tags = {category, *types}
    scope = published.default_rate.service_scope if published else None
    if is_cafe(tags, name, metadata if published is None else None) or scope == "cafe_visit":
        return Group.FOOD, "cafe", Unit.VISIT
    if category in ACCOMMODATION_TYPES or (category not in FOOD_TYPES and tags & ACCOMMODATION_TYPES):
        return Group.ACCOMMODATION, "night", Unit.NIGHT
    if (tags & SNACK_TYPES and category != "restaurant") or scope == "snack_per_person":
        return Group.FOOD, "snack", Unit.MEAL
    if tags & FOOD_TYPES:
        return Group.FOOD, "meal", Unit.MEAL
    if tags & TRANSPORT_TYPES:
        return Group.TRANSPORT, "transport", Unit.VISIT
    return Group.SIGHTSEEING, category or "sightseeing", Unit.VISIT


def optional_int(value):
    return None if value == "" or value is None else int(value)


class PriceMetadata:
    def __init__(self, path: Path, version: str):
        self.version = version
        self.rows = {}
        direct_ids = defaultdict(list)
        pass_areas = defaultdict(set)
        with path.open(encoding="utf-8-sig", newline="") as stream:
            for row in csv.DictReader(stream):
                place_id = row["place_id"]
                if (not place_id or place_id in self.rows or row["normalization_version"] != version
                        or row["agent_c_price_route"] not in ROUTES):
                    raise ValueError("Invalid price snapshot identity, version or route")
                for key, kind in JSON_COLUMNS.items():
                    row[key] = json.loads(row[key])
                    if not isinstance(row[key], kind):
                        raise ValueError(f"Invalid snapshot JSON column {key}")
                for key in ("price_min_vnd", "price_max_vnd", "normalized_min_vnd", "normalized_max_vnd"):
                    row[key] = optional_int(row[key])
                self.rows[place_id] = row
                if row["agent_c_price_route"] == "DIRECT":
                    direct_ids[row["primary_taxonomy"]].append(place_id)
                if row["shared_cost_key_candidate"]:
                    pass_areas[row["shared_cost_key_candidate"]].add(row["area_id"])
        if not self.rows:
            raise ValueError("Empty price snapshot")
        self.direct_ids = {key: tuple(sorted(ids)) for key, ids in direct_ids.items()}
        self.pass_areas = dict(pass_areas)


@lru_cache(maxsize=4)
def load_metadata(path: Path, version: str) -> PriceMetadata:
    return PriceMetadata(path, version)


def snapshot_matches(raw, metadata):
    return (raw.get("min"), raw.get("max"), raw.get("currency"), raw.get("price_status")) == (
        metadata["price_min_vnd"], metadata["price_max_vnd"], metadata["currency_db"], metadata["price_status_db"],
    )


def valid_bounds(lo, hi):
    return type(lo) is int and type(hi) is int and 0 <= lo <= hi <= 2**63 - 1


def cafe_meal_record(record):
    """Select a separately sourced main dish quote, never reuse a drink price."""
    raw = (record.price or {}) if record else {}
    quote = raw.get("meal_option")
    if (NAMESPACE in raw or raw.get("scope") != "cafe_visit" or not isinstance(quote, dict)
            or quote.get("scope") not in MEAL_SCOPES or quote.get("unit") != Unit.MEAL
            or quote.get("currency") != "VND" or not valid_bounds(quote.get("min"), quote.get("max"))
            or not quote["min"] or not isinstance(quote.get("source_urls"), list)
            or not quote["source_urls"] or not all(isinstance(s, str) and s.strip() for s in quote["source_urls"])):
        return None
    return record.model_copy(update={"price": quote})


def known_price(lo, hi, unit, status, *, sources=(), conditions=(), **details):
    if not valid_bounds(lo, hi):
        return Price(warnings=["invalid_price_range"], **details)
    if status == PriceStatus.VERIFIED_FREE:
        if (lo, hi) != (0, 0):
            return Price(warnings=["invalid_free_price"], **details)
        confidence = 1
    elif status not in {PriceStatus.VERIFIED, PriceStatus.ESTIMATED, PriceStatus.UNVERIFIED} or hi == 0:
        return Price(warnings=["unverified_free_or_unknown_price"], **details)
    else:
        confidence = {PriceStatus.VERIFIED: 1, PriceStatus.ESTIMATED: .7, PriceStatus.UNVERIFIED: .5}[status]
    return Price(price_min=lo, price_max=hi, price_unit=unit, price_status=status, confidence=confidence,
                 source_urls=list(sources), conditions=list(conditions), **details)


def catalog_status(status, sources):
    if status == "VERIFIED_FREE" and sources:
        return PriceStatus.VERIFIED_FREE
    if status == "VERIFIED" and sources:
        return PriceStatus.VERIFIED
    if status == "ESTIMATED" and sources:
        return PriceStatus.ESTIMATED
    return PriceStatus.UNVERIFIED


def scope_matches(scope, role):
    if not isinstance(scope, str):
        return False
    if role == "meal":
        return scope in MEAL_SCOPES
    if role == "cafe":
        return scope == "cafe_visit"
    if role == "snack":
        return scope == "snack_serving"
    if role == "night":
        return scope == "lodging_night"
    return scope in ADMISSION_SCOPES


def calculate(rule, selection, party_size, unit):
    try:
        CALCULATION.validate_python(rule)
    except ValidationError:
        return Price(warnings=["price_calculation_invalid"])
    inputs = selection.calculation_inputs
    if (not selection.conditions_confirmed or unit != rule.get("output_unit")
            or not set(rule["required_inputs"]) <= inputs.keys()
            or any(inputs[key] in ("", None) for key in rule["required_inputs"])):
        return Price(warnings=["calculation_inputs_required"])
    operation = rule["operation"]
    divisor = inputs.get(rule.get("divisor_input"))
    if operation == "MULTIPLY":
        count = inputs.get(rule["quantity_input"])
        if (type(count) is int and count > 0 and inputs["ticket_kind"] == "single_monument"
                and inputs["eligible_audience"] is True and inputs["tariff_confirmed"] is True):
            amount = count * rule["rate_vnd"]
            return known_price(amount, amount, unit, PriceStatus.ESTIMATED,
                               sources=rule["source_urls"], conditions=rule["guards"])
    if type(divisor) is not int or not party_size or not 0 < divisor <= party_size:
        return Price(warnings=["invalid_rider_count"])
    total = None
    if operation == "DIVIDE":
        capacity = inputs.get("boat_capacity")
        boats = inputs.get("boat_count", 1)
        if (type(capacity) is int and capacity > 0 and type(boats) is int and boats > 0
                and divisor <= capacity * boats
                and all(isinstance(inputs[key], str) and inputs[key].strip() for key in ("route", "pier"))):
            total = inputs.get(rule["amount_input"])
    elif (operation == "DIVIDE_TIER_AMOUNT" and inputs["service_kind"] == "hand_rowed_boat"
          and inputs["tariff_confirmed"] is True):
        total = next((tier["boat_total_vnd"] for tier in rule["tiers"]
                      if tier["min_riders"] <= divisor <= tier["max_riders"]), None)
    if type(total) is not int or not 0 < total <= 2**63 - 1:
        return Price(warnings=["valid_group_booking_required"])
    return Price(price_min=total / divisor, price_max=total / divisor, price_unit=unit,
                 price_status=PriceStatus.ESTIMATED, confidence=.7, booking_total_vnd=total,
                 source_urls=rule["source_urls"], conditions=rule["guards"])


def normalize_legacy_price(record, metadata, role, unit, *, selection=None, children=None, party_size=None,
                           shared_scope_in_area=False):
    selection = selection or PriceSelection()
    raw = record.price or {} if record else {}
    if not record:
        return Price(warnings=["catalog_price_missing"])
    if not metadata:
        # A producer may attach a scoped monetary observation, but price_level is ordinal.
        if (raw.get("currency") == "VND" and (children == 0 or selection.conditions_confirmed)
                and not selection.outside_standard_scope and scope_matches(raw.get("scope"), role)):
            lo, hi = raw.get("min"), raw.get("max")
            if raw.get("unit") == unit:
                return known_price(lo, hi, unit, PriceStatus.UNVERIFIED,
                                   sources=raw.get("source_urls") or ())
            rooms = selection.calculation_inputs.get("rooms")
            if (unit == Unit.NIGHT and raw.get("unit") == "VND_PER_ROOM_NIGHT" and selection.conditions_confirmed
                    and type(rooms) is int and party_size and 0 < rooms <= party_size
                    and valid_bounds(lo, hi) and hi > 0):
                return Price(price_min=lo * rooms / party_size, price_max=hi * rooms / party_size,
                             price_unit=unit, price_status=PriceStatus.UNVERIFIED, confidence=.5,
                             booking_total_vnd=lo * rooms, booking_max_total_vnd=hi * rooms,
                             conditions=["Confirmed room allocation for the whole party"])
        return Price(warnings=["price_metadata_missing"])
    if not snapshot_matches(raw, metadata):
        return Price(warnings=["price_snapshot_changed"])
    route = metadata["agent_c_price_route"]
    shared = metadata["shared_cost_key_candidate"]
    purchase = selection.pass_purchase
    matches_pass = selection.service_scope == shared if shared else shared_scope_in_area
    if (purchase and matches_pass and selection.conditions_confirmed and record.place_id in purchase.covered_place_ids
            and unit == Unit.VISIT and role != "cafe" and not selection.outside_standard_scope):
        return known_price(purchase.min, purchase.max, unit,
                           PriceStatus.VERIFIED_FREE if purchase.max == 0 else PriceStatus.VERIFIED,
                           sources=[purchase.source], shared_cost_key=purchase.product_key)
    if route in {"RESOLVE_PARENT_PASS", "VERIFY_TARIFF"}:
        return Price(warnings=["shared_tariff_confirmation_required"])
    if route == "CALCULATE_WITH_INPUTS":
        if selection.outside_standard_scope:
            return Price(warnings=["price_scope_or_unit_mismatch"])
        return calculate(metadata["calculation_json"], selection, party_size, unit)
    if route in {"MATCH_PRODUCT", "MATCH_SOURCE_TARIFF"}:
        if shared:
            return Price(warnings=["shared_tariff_confirmation_required"])
        rates = metadata["conditional_rates_json"]
        try:
            TARIFFS.validate_python(rates)
        except ValidationError:
            return Price(warnings=["legacy_tariff_invalid"])
        index = selection.rate_index
        if (not selection.conditions_confirmed or not selection.service_scope or index is None
                or index >= len(rates)):
            return Price(warnings=["conditional_service_or_tariff_required"])
        matches_scope = (selection.service_scope == metadata["phase2_reported_scope"] if route == "MATCH_PRODUCT"
                         else scope_matches(selection.service_scope, role))
        rate = rates[index]
        if (not matches_scope or rate["unit"] != unit or rate["currency"] != "VND"
                or selection.outside_standard_scope):
            return Price(warnings=["price_scope_or_unit_mismatch"])
        sources = rate["source_urls"]
        return known_price(rate["min_vnd"], rate["max_vnd"], unit, catalog_status(rate["price_status"], sources),
                           sources=sources, conditions=rate["conditions"])
    if route == "DIRECT":
        status = metadata["normalized_price_status"]
        declared = metadata["normalized_unit"]
        scope = metadata["normalized_scope"]
        if (metadata["normalized_currency"] != "VND" or (declared != unit and declared != "VND_FREE")
                or not scope_matches(scope, role) or selection.outside_standard_scope
                or (selection.service_scope and selection.service_scope != scope)
                or (status != "VERIFIED_FREE" and children != 0 and not selection.conditions_confirmed)):
            return Price(warnings=["price_scope_or_unit_mismatch"])
        sources = metadata["normalized_source_urls_json"]
        return known_price(metadata["normalized_min_vnd"], metadata["normalized_max_vnd"], unit,
                           catalog_status(status, sources), sources=sources,
                           conditions=metadata["normalized_conditions_json"])
    return Price(warnings=["price_unit_or_scope_unknown"])


NAMESPACE = "agent_c_budget"
PUBLISHED_SCOPES = {
    "meal": MEAL_SCOPES | {"shared_dish_meal", "shared_seafood_meal"},
    "cafe": {"cafe_visit"},
    "snack": {"snack_serving", "snack_per_person"},
    "night": {"lodging_night"},
    "transport": set(),
}
PUBLISHED_ADMISSION_SCOPES = ADMISSION_SCOPES | {
    "worship_site_public_access", "public_street_or_view", "public_market_walk", "open_nature_access",
    "managed_nature_admission", "open_village_walk", "museum_admission", "public_beach_access",
    "basic_heritage_admission", "basic_activity_per_person", "public_mall_access", "public_park_or_lakeside",
    "church_public_access", "scenic_garden_admission", "showroom_visit", "basic_park_admission",
    "beach_access_by_entrance", "hot_spring_basic_pool", "orchard_basic_visit", "named_activity_package",
    "bird_site_admission", "managed_beach_admission", "cable_car_and_park", "round_trip_cable_car",
    "hue_citadel_shared_admission", "hoi_an_heritage_route_pass", "island_round_trip_and_admission",
    "boat_and_admission", "checkin_with_drink", "island_ferry_round_trip", "hoi_an_pay_per_monument",
    "private_hand_rowed_boat_cost_share", *TOUR_SCOPES,
}
AUDIENCE_CONFIRMATION_SCOPES = {
    "safari_standard_entry", "water_park_day_pass", "theme_park_day_pass", "theme_park_admission",
    "beach_access_by_entrance", "show_seat",
}
UNIT_BY_ROLE = {"cafe": Unit.DRINK, "snack": Unit.SNACK}
PUBLISHED_UNITS = {member.value: member for member in Unit}
CONFIDENCE = {"HIGH": 1, "MEDIUM": .7, "LOW": .5}


def read_published_price(record):
    raw = (record.price or {}) if record else {}
    if NAMESPACE in raw:
        try:
            return PublishedPrice.model_validate(raw[NAMESPACE]), None
        except ValidationError as exc:
            paths = {tuple(error["loc"][:2]) for error in exc.errors()}
            if ("resolution", "conditional_rates") in paths:
                return None, "published_tariff_invalid"
            if ("resolution", "calculation") in paths:
                return None, "published_calculation_invalid"
            return None, "published_price_invalid"
    if record and record.category == "hotel" and "hotel_budget" in raw:
        hotel = read_hotel_rate(raw)
        return hotel, None if hotel is not None else "hotel_price_invalid"
    return None, "published_price_missing"


def tariff_children(role, children):
    """Children only affect which tariff applies outside food, where they pay the adult price."""
    return 0 if children is not None and (role == "meal" or role in FOOD_ROLES) else children


def charge_meal_payers(price, payers, party_size):
    """Average a per-guest food price over the whole party, charging only its payers."""
    if (price.price_min is None or price.booking_total_vnd is not None
            or not payers or not party_size or payers >= party_size):
        return price
    low, high = price.price_min * payers, price.price_max * payers
    return price.model_copy(update={
        "price_min": low / party_size, "price_max": high / party_size,
        "booking_total_vnd": floor(low), "booking_max_total_vnd": ceil(high),
        "per_diner_max_vnd": price.price_max, "warnings": [*price.warnings, "young_children_eat_free"],
    })


SHARED_PURCHASE_WARNINGS = frozenset({
    "published_shared_purchase_required", "shared_tariff_confirmation_required",
})


def requires_shared_purchase(price):
    return bool(price.shared_cost_key or SHARED_PURCHASE_WARNINGS.intersection(price.warnings)
                or (price.shared_product_key and (price.price_min is None or price.price_source == "LLM")))


def normalize_price(record, metadata, role, unit, *, selection=None, children=None, party_size=None,
                    shared_scope_in_area=False, published_record=None, required=False, document_charge=False):
    published, reason = published_record if published_record is not None else read_published_price(record)
    children = tariff_children(role, children)
    if reason in {"published_tariff_invalid", "published_calculation_invalid", "hotel_price_invalid"}:
        return Price(warnings=[reason])
    if published:
        current = resolve_published_price(published, record.place_id, role, unit, selection or PriceSelection(),
                                          children, party_size, required=required)
        # Only an explicitly confirmed alternate service can use its own legacy observation.
        if (current.price_min is not None or not selection or not selection.conditions_confirmed
                or not selection.service_scope or selection.outside_standard_scope
                or selection.service_scope in {published.default_rate.service_scope, current.shared_product_key,
                                               published.resolution.shared_cost_key_candidate}
                or "published_scope_or_unit_mismatch" not in current.warnings
                or (not metadata and record.price.get("scope") != selection.service_scope)):
            if document_charge:
                rate = published.default_rate
                scope, charge_unit = rate.service_scope, PUBLISHED_UNITS.get(rate.unit)
                if selection and selection.rate_index is not None and current.price_max is not None:
                    tariff = published.resolution.conditional_rates[selection.rate_index]
                    scope = tariff.get("service_scope")
                    charge_unit = PUBLISHED_UNITS.get(tariff.get("unit"))
                elif (selection and selection.service_scope and selection.service_scope != scope
                      and current.price_max is not None):
                    tariffs = [tariff for tariff in published.resolution.conditional_rates
                               if tariff.get("service_scope") == selection.service_scope
                               and (tariff.get("min_vnd"), tariff.get("max_vnd")) ==
                               (current.price_min, current.price_max)]
                    if len(tariffs) == 1:
                        scope = selection.service_scope
                        charge_unit = PUBLISHED_UNITS.get(tariffs[0].get("unit"))
                if (published.resolution.calculation or
                        "published_audience_tariff_estimate" in current.warnings):
                    scope = None
                current.charge_scope = scope
                current.charge_unit = charge_unit
            return current
        reason = "published_alternate_service_not_covered"
    legacy = normalize_legacy_price(record, metadata, role, unit, selection=selection, children=children,
                                    party_size=party_size, shared_scope_in_area=shared_scope_in_area)
    legacy.price_fallback_reason = reason
    legacy.warnings.insert(0, f"price_fallback:{reason}")
    legacy.published_price = published
    if metadata:
        legacy.shared_product_key = metadata["shared_cost_key_candidate"] or None
    if legacy.price_min is not None:
        legacy.price_source = "LEGACY"
    if document_charge and metadata:
        if metadata["agent_c_price_route"] == "DIRECT":
            legacy.charge_scope = metadata["normalized_scope"]
            legacy.charge_unit = PUBLISHED_UNITS.get(metadata["normalized_unit"])
        elif (legacy.price_max is not None and selection and selection.rate_index is not None
              and metadata["agent_c_price_route"] in {"MATCH_PRODUCT", "MATCH_SOURCE_TARIFF"}):
            tariff = metadata["conditional_rates_json"][selection.rate_index]
            legacy.charge_scope = tariff.get("service_scope")
            legacy.charge_unit = PUBLISHED_UNITS.get(tariff.get("unit"))
    return legacy


def resolve_published_price(published, place_id, role, unit, selection, children, party_size, *, required=False):
    rate = published.default_rate
    resolution = published.resolution
    product = rate.shared_cost_key or resolution.shared_cost_key_candidate
    result = Price(published_price=published, shared_product_key=product, source_price_status=rate.price_status)
    if rate.catalog_warning:
        result.warnings.append(rate.catalog_warning)

    def unresolved(reason, *extra):
        result.warnings.extend([reason, *extra])
        return result

    try:
        TARIFFS.validate_python(resolution.conditional_rates)
    except ValidationError:
        return unresolved("published_tariff_invalid")
    if resolution.calculation:
        try:
            CALCULATION.validate_python(resolution.calculation)
        except ValidationError:
            return unresolved("published_calculation_invalid")

    if rate.price_status == "UNKNOWN":
        return unresolved("published_price_unknown")
    if published.dataset_sha256 == REVIEWED_DATASET and place_id in UNRESOLVED_EVIDENCE:
        return unresolved("published_identity_or_evidence_unresolved")
    source_unit = PUBLISHED_UNITS.get(rate.unit)
    if source_unit is None:
        result.warnings.append("published_unit_unsupported")
    scope = selection.service_scope
    private_alternative = (
        published.dataset_sha256 == REVIEWED_DATASET and place_id == "curated-can_tho-65ae84e95204"
        and scope == "private_boat" and selection.conditions_confirmed
    )
    # A separately scoped tariff can be selected only with explicit applicability
    # and its own published evidence. A rate for the shared product stays shared.
    index = selection.rate_index
    if (product and index is not None and index < len(resolution.conditional_rates)
            and selection.conditions_confirmed and not selection.outside_standard_scope
            and selection.pass_purchase is None):
        tariff = resolution.conditional_rates[index]
        if (tariff.get("service_scope") == scope
                and scope_matches(scope or "", role)
                and scope not in {product, rate.service_scope, resolution.shared_cost_key_candidate}
                and tariff.get("shared_cost_key") is None):
            standalone = resolve_published_tariff(tariff, unit)
            if standalone.price_min is not None:
                return standalone.model_copy(update={"published_price": published, "price_source": "SUPABASE",
                                                      "shared_product_key": product})
    if selection.outside_standard_scope or (scope and scope not in {
        rate.service_scope, product, resolution.shared_cost_key_candidate,
    } and not private_alternative):
        return unresolved("published_scope_or_unit_mismatch")
    indicative_hotel = published.normalization_version == HOTEL_RATE_VERSION
    approved = selection.conditions_confirmed and scope is not None
    scoped = rate.service_scope in PUBLISHED_SCOPES.get(role, PUBLISHED_ADMISSION_SCOPES)
    simple_unit = source_unit in {unit, UNIT_BY_ROLE.get(role), Unit.FREE} and source_unit is not None
    convertible = source_unit is not None and unit_for_service(rate.service_scope, source_unit, unit)
    if not scoped or not (simple_unit or convertible):
        return unresolved("published_scope_or_unit_mismatch")

    trip = selection.trip
    purchase = selection.pass_purchase
    shared_key = None
    if product and purchase:
        if (not approved or place_id not in purchase.covered_place_ids
                or (selection.rate_index is None and (purchase.min, purchase.max) != (rate.min_vnd, rate.max_vnd))):
            return unresolved("published_shared_purchase_required")
        shared_key = purchase.product_key
    elif product:
        if selection.rate_index is None:
            shared_key = estimated_pass_key(published, selection, product, party_size, required)
            if (not shared_key and resolution.route != "MATCH_SOURCE_TARIFF" and not resolution.calculation
                    and source_unit == Unit.VISIT
                    and citadel_age_required(published, selection, product, party_size, required)):
                return unresolved("published_shared_purchase_required", "published_child_ages_required")
        if not shared_key:
            return unresolved("published_shared_purchase_required")
        result.warnings.append("published_single_visit_pass_estimate")

    if resolution.route == "MATCH_SOURCE_TARIFF" and selection.rate_index is None:
        if not resolution.conditional_rates:
            return unresolved("published_tariff_missing")
        counts = tariff_counts(published, place_id, selection)
        if not counts or shared_key:
            if (not shared_key and trip and trip.party_size and trip.adults is not None
                    and uses_reviewed_child_age_tariff(published, place_id) and missing_eligible_ages(trip, 7, 16)):
                known_fares = reviewed_child_tariff_counts(resolution.conditional_rates, trip)
                if known_fares and all(resolve_published_tariff(resolution.conditional_rates[index], unit).price_min
                                       is not None for index in known_fares):
                    return unresolved("published_child_ages_required")
            return unresolved("published_tariff_selection_required")
        return apply_audience_tariffs(result, resolution.conditional_rates, counts, unit, rate.confidence)

    requires_confirmation = (
        rate.requires_conditions or children != 0 or product or resolution.calculation
        or resolution.conditional_rates or rate.service_scope in AUDIENCE_CONFIRMATION_SCOPES or convertible
    )
    assumption = None
    if requires_confirmation and not (approved or shared_key or indicative_hotel):
        assumption, blocker = standard_planning_rate(published, place_id, selection, source_unit, required)
        if blocker:
            return unresolved(blocker)
    if resolution.calculation:
        if role in PUBLISHED_SCOPES or product or not monument_applicable(published, selection):
            return unresolved("published_scope_or_unit_mismatch")
        if approved and (source_unit != Unit.TOUR or private_alternative):
            try:
                computed = calculate(resolution.calculation, selection, party_size, unit)
            except (KeyError, TypeError, ValueError, OverflowError):
                return unresolved("published_calculation_invalid")
            if computed.price_min is None:
                return unresolved("published_calculation_inputs_required", *computed.warnings)
            return computed.model_copy(update={
                "warnings": [*result.warnings, "published_unit_converted"],
                "published_price": published, "price_source": "SUPABASE", "confidence": CONFIDENCE[rate.confidence],
                "source_price_status": PriceStatus(rate.price_status),
            })
        # A separately documented tour may cover the visit without using a
        # private-boat calculation. Only the audited tour scenario qualifies.
        if source_unit != Unit.TOUR or (assumption is None and not approved):
            return unresolved("published_calculation_inputs_required")
    if selection.rate_index is not None:
        index = selection.rate_index
        if not approved or index >= len(resolution.conditional_rates):
            return unresolved("published_tariff_selection_required")
        alternative = resolve_published_tariff(resolution.conditional_rates[index], unit)
        if alternative.price_min is None:
            return unresolved("published_tariff_invalid", *alternative.warnings)
        if product and (purchase.min, purchase.max) != (alternative.price_min, alternative.price_max):
            return unresolved("published_shared_purchase_required")
        return alternative.model_copy(update={
            "warnings": result.warnings + alternative.warnings,
            "published_price": published, "price_source": "SUPABASE", "shared_product_key": product,
            "shared_cost_key": shared_key,
        })
    lo, hi = rate.min_vnd, rate.max_vnd
    booking_min = booking_max = None
    rooms = ()
    if shared_key and not purchase and product == "hue_citadel_admission" and trip.children:
        child_total = citadel_child_fare(published, trip) * trip.children
        booking_min, booking_max = lo * trip.adults + child_total, hi * trip.adults + child_total
        lo, hi = booking_min / party_size, booking_max / party_size
        result.warnings.append("published_audience_tariff_estimate")
    if source_unit == Unit.MONUMENT and (not approved or not monument_applicable(published, selection)):
        return unresolved("published_monument_selection_required")
    if source_unit == Unit.BOAT_TRIP:
        return unresolved("published_calculation_inputs_required")
    if source_unit == Unit.ROOM_NIGHT:
        rooms = selection.room_occupancies
        if indicative_hotel and (not trip or not trip.nights):
            return unresolved("hotel_stay_dates_required")
        if not trip or not trip.nights or not (approved or indicative_hotel) or not rooms or sum(rooms) != party_size:
            return unresolved("published_room_allocation_required")
        if indicative_hotel and (published.hotel_reference_occupancy is None
                                 or max(rooms) > published.hotel_reference_occupancy):
            return unresolved("hotel_room_rate_basis_unverified")
        booking_min, booking_max = lo * len(rooms), hi * len(rooms)
        if booking_max > 2**63 - 1:
            return unresolved("published_tariff_invalid")
        lo, hi = booking_min / party_size, booking_max / party_size
    if source_unit == Unit.GROUP_VISIT:
        attendees = selection.calculation_inputs.get("actual_attendees", party_size if role == "meal" else None)
        if (not (approved or (role == "meal" and assumption)) or type(attendees) is not int
                or not party_size or not 0 < attendees <= party_size
                or (role != "meal" and attendees != party_size)):
            return unresolved("published_group_size_required")
        booking_min, booking_max = lo, hi
        lo, hi = lo / party_size, hi / party_size
    if role == "meal" and party_size:
        diners = selection.calculation_inputs.get("actual_attendees", party_size)
        if type(diners) is not int or not 0 < diners <= party_size:
            return unresolved("published_diner_count_required")
        if source_unit == Unit.MEAL:
            lo, hi = lo * diners / party_size, hi * diners / party_size
        if "actual_attendees" not in selection.calculation_inputs:
            result.warnings.append("meal_attendees_default_trip_party")
    if assumption:
        result.warnings.append(assumption)
    if convertible:
        result.warnings.append("published_unit_converted")
    # Monetary conversions store per-person amounts. The original charge unit
    # and its unmodified bounds remain in published_price.
    normalized_unit = unit if source_unit in {Unit.ROOM_NIGHT, Unit.GROUP_VISIT} else source_unit
    status = PriceStatus(rate.price_status)
    if (assumption or (shared_key and not purchase)) and status in {PriceStatus.VERIFIED_PRICE, PriceStatus.DOCUMENTED_PRICE}:
        status = PriceStatus.ESTIMATED
    return result.model_copy(update={
        "price_min": lo, "price_max": hi, "price_unit": normalized_unit,
        "comparison_unit": unit if normalized_unit != unit else None,
        "price_status": status, "confidence": CONFIDENCE[rate.confidence],
        "source_urls": rate.source_urls, "conditions": [rate.conditions], "price_source": "SUPABASE",
        "shared_cost_key": shared_key,
        "booking_total_vnd": booking_min, "booking_max_total_vnd": booking_max,
        "room_occupancies": rooms,
    })


def apply_audience_tariffs(result, rates, counts, unit, default_confidence):
    fares = [(resolve_published_tariff(rates[index], unit, default_confidence), count)
             for index, count in counts.items() if count]
    size = sum(count for _, count in fares)
    if not size or any(fare.price_min is None for fare, _ in fares):
        result.warnings.append("published_tariff_invalid")
        return result
    source_statuses = {fare.source_price_status for fare, _ in fares}
    source_status = next(iter(source_statuses)) if len(source_statuses) == 1 else None
    lo = sum(fare.price_min * count for fare, count in fares)
    hi = sum(fare.price_max * count for fare, count in fares)
    return result.model_copy(update={
        "price_min": lo / size, "price_max": hi / size, "price_unit": unit,
        "booking_total_vnd": lo, "booking_max_total_vnd": hi,
        "price_status": PriceStatus.ESTIMATED_FREE if hi == 0 else PriceStatus.ESTIMATED,
        "confidence": min(CONFIDENCE[default_confidence], *(fare.confidence for fare, _ in fares)),
        "source_urls": list(dict.fromkeys(url for fare, _ in fares for url in fare.source_urls)),
        "conditions": list(dict.fromkeys(condition for fare, _ in fares for condition in fare.conditions)),
        "price_source": "SUPABASE", "warnings": [*result.warnings, "published_audience_tariff_estimate"],
        "source_price_status": source_status,
    })


def resolve_published_tariff(rate, unit, default_confidence=None):
    sources = rate.get("source_urls")
    conditions = rate.get("conditions")
    try:
        valid_sources = isinstance(sources, list) and all(
            isinstance(url, str) and urlsplit(url).scheme in {"http", "https"} and urlsplit(url).hostname
            for url in sources
        )
    except ValueError:
        valid_sources = False
    if (rate.get("currency") != "VND" or rate.get("unit") != unit or not valid_sources
            or not isinstance(conditions, list) or not all(isinstance(item, str) for item in conditions)):
        return Price()
    lo, hi = rate.get("min_vnd"), rate.get("max_vnd")
    status = rate.get("price_status")
    if (not valid_bounds(lo, hi) or not sources
            or not isinstance(status, str)
            or status not in {"VERIFIED", "VERIFIED_PRICE", "DOCUMENTED_PRICE",
                              "ESTIMATED", "VERIFIED_FREE", "ESTIMATED_FREE", "UNVERIFIED"}
            or (hi > 0 and status in {"VERIFIED_FREE", "ESTIMATED_FREE"})):
        return Price()
    if hi == 0 and (status in {"VERIFIED_FREE", "ESTIMATED_FREE"}
                    or rate.get("basis") == "PUBLISHED_TARIFF"):
        free_status = PriceStatus.VERIFIED_FREE if status == "VERIFIED_FREE" else PriceStatus.ESTIMATED_FREE
        price = Price(price_min=0, price_max=0, price_unit=unit, price_status=free_status, confidence=.7,
                      source_urls=sources, conditions=conditions)
    elif hi > 0 and status in {"VERIFIED_PRICE", "DOCUMENTED_PRICE"} and lo > 0:
        price = Price(price_min=lo, price_max=hi, price_unit=unit, price_status=PriceStatus(status),
                      confidence=1 if status == "VERIFIED_PRICE" else .7, source_urls=sources, conditions=conditions)
    else:
        price = known_price(lo, hi, unit, catalog_status(status, sources),
                            sources=sources, conditions=conditions)
    if price.price_min is not None:
        price.source_price_status = PriceStatus(status)
    label = rate.get("confidence_label") or default_confidence
    if price.price_min is not None and isinstance(label, str) and label in CONFIDENCE:
        price.confidence = CONFIDENCE[label]
    return price
