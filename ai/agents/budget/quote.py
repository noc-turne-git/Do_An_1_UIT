"""Total one place's catalog price for a party, using Agent C's price rules only."""
from math import ceil, floor
from statistics import median

from ai.planning.place_references import place_key
from ai.schemas.cost_tools import CostItem
from shared.contracts import RoomRequirement

from .contracts import Group, PriceSelection, PriceStatus, PriceTripContext, Unit
from .hotel_prices import HOTEL_RATE_VERSION, room_occupancies
from .prices import (
    ADULT_FARE_ESTIMATE, charge_meal_payers, estimate_with_adult_fare, normalize_price, profile, read_published_price,
)

MINIMUM_AREA_SAMPLES = 3
PRICE_GROUPS = {
    PriceStatus.VERIFIED: 'verified', PriceStatus.VERIFIED_PRICE: 'verified', PriceStatus.DOCUMENTED_PRICE: 'verified',
    PriceStatus.ESTIMATED: 'estimated', PriceStatus.UNVERIFIED: 'estimated',
    PriceStatus.VERIFIED_FREE: 'free', PriceStatus.ESTIMATED_FREE: 'free',
    PriceStatus.UNKNOWN: 'unknown',
}
# Checked in order. Anything else means that no usable price is stored.
MISSING_REASONS = {
    'child_ages': {'published_child_ages_required'},
    'child_price': {'published_audience_details_required'},
    'room_allocation': {'published_room_allocation_required', 'hotel_room_rate_basis_unverified'},
    'shared_ticket': {'published_shared_purchase_required', 'shared_tariff_confirmation_required'},
    'invalid_price': {'published_tariff_invalid', 'published_calculation_invalid', 'hotel_price_invalid',
                      'legacy_tariff_invalid', 'price_calculation_invalid', 'invalid_price_range',
                      'invalid_free_price', 'published_identity_or_evidence_unresolved'},
    'service_details': {
        'published_service_details_required', 'published_service_scope_required', 'published_conditions_required',
        'published_calculation_inputs_required', 'published_tariff_selection_required',
        'published_monument_selection_required', 'published_group_size_required', 'published_scope_or_unit_mismatch',
        'calculation_inputs_required',
        'conditional_service_or_tariff_required', 'price_scope_or_unit_mismatch',
    },
}


def missing_reason(price):
    return next((reason for reason, codes in MISSING_REASONS.items() if codes.intersection(price.warnings)), 'price')


def is_lodging(record, metadata):
    return _profile(record, metadata, read_published_price(record)[0])[0] == Group.ACCOMMODATION


def _profile(record, metadata, published):
    return profile(record.primary_taxonomy or record.category, record.types, record.name, metadata, published=published)


def _price(record, metadata, profiled, published, *, adults, children, ages, nights, rooms, visit_date):
    _, role, unit = profiled
    size = adults + children
    # A standalone quote is not tied to an itinerary, so the whole day is available.
    trip = PriceTripContext(adults=adults, children=children, children_ages=tuple(ages), party_size=size,
                            dates=(visit_date,), nights=nights or 0, destination_city=None,
                            destination_province=None, activity_windows=((0, 1440),))
    selection = PriceSelection(trip=trip, room_occupancies=rooms,
                               calculation_inputs={'actual_attendees': size} if role == 'meal' else {})
    source = record, metadata, role, unit
    options = dict(selection=selection, children=children, party_size=size, published_record=published)
    # Agent C applies the same estimate. An age that decides the fare can still be asked in chat.
    return estimate_with_adult_fare(normalize_price(*source, **options), *source, ages_askable=True, **options)


def quote_place(record, metadata, party, *, nights=None, meals=1, room_count=None, occupancies=(), visit_date=None):
    """Return the item and, for a shared ticket, the purchase key used to charge it once."""
    published = read_published_price(record)
    group, role, unit = profiled = _profile(record, metadata, published[0])
    category = {'night': 'lodging', 'meal': 'meal', 'cafe': 'cafe', 'snack': 'snack'}.get(
        role, 'ticket' if group == Group.SIGHTSEEING else 'other')
    item = dict(place_id=record.place_id, name=record.name, category=category)
    if group == Group.TRANSPORT:
        return CostItem(**item, status='UNPRICED', missing='service_details'), None

    rooms = ()
    if category == 'lodging' and published[0] and published[0].normalization_version == HOTEL_RATE_VERSION:
        requirement = (RoomRequirement(occupancies=occupancies) if occupancies else
                       RoomRequirement(room_count=room_count) if room_count else None)
        rooms = room_occupancies(party.total, published[0].hotel_reference_occupancy, requirement,
                                 published[0].hotel_max_occupancy)
    arguments = dict(nights=nights, rooms=rooms, visit_date=visit_date)
    price = _price(record, metadata, profiled, published, adults=party.adults, children=party.children,
                   ages=party.children_ages, **arguments)
    charged, missing = party.total, None
    if price.price_min is None and party.children and party.adults and category == 'ticket':
        # The child fare depends on a fact that is still missing. Quote the adults and report the remainder.
        adult = _price(record, metadata, profiled, published, adults=party.adults, children=0, ages=(), **arguments)
        if adult.price_min is not None:
            missing = 'child_ages' if missing_reason(price) == 'child_ages' else 'child_price'
            price, charged = adult, party.adults
            if price.price_max == 0:
                # The stored admission itself is free, with no separate audience tariff.
                charged, missing = party.total, None

    item.update(_rate_details(price, published[0]))
    if group == Group.FOOD and (payers := party.meal_payers):
        price = charge_meal_payers(price, payers, party.total)
        charged = payers
    if price.price_min is None:
        reason = missing_reason(price)
        if reason == 'invalid_price':
            item.update(unit=None, unit_min=None, unit_max=None)
        return CostItem(**item, status='UNPRICED', missing=reason), None

    low, high = ((price.booking_total_vnd, price.booking_max_total_vnd or price.booking_total_vnd)
                 if price.booking_total_vnd is not None else (price.price_min * charged, price.price_max * charged))
    # A lodging booking total covers one night; food prices cover one meal or drink.
    times = nights if category == 'lodging' else meals if category in {'meal', 'cafe', 'snack'} else 1
    item.update(charged_people=charged, child_fare_estimated=ADULT_FARE_ESTIMATE in price.warnings, rooms=list(price.room_occupancies),
                nights=nights if category == 'lodging' else None,
                meals=meals if category in {'meal', 'cafe', 'snack'} else None)
    return CostItem(**item, status='PARTIAL' if missing else 'PRICED', missing=missing,
                    price_group=PRICE_GROUPS[price.price_status], price_status=price.price_status.value,
                    total_min=floor(round(low * times, 6)), total_max=ceil(round(high * times, 6))), price.shared_cost_key


def _rate_details(price, published):
    audience = 'published_audience_tariff_estimate' in price.warnings
    details = dict(audience_tariff=audience, fares=[line.model_dump() for line in price.fare_lines] if audience else [])
    if published and price.price_source != 'LEGACY':
        rate = published.default_rate
        details.update(conditions=[rate.conditions], source_urls=price.source_urls or rate.source_urls,
                       snapshot_as_of=published.snapshot_as_of, catalog_warning=rate.catalog_warning)
        if rate.min_vnd is not None and not audience:
            details.update(unit=rate.unit, unit_min=rate.min_vnd, unit_max=rate.max_vnd)
    elif price.price_min is not None:
        details.update(conditions=price.conditions, source_urls=price.source_urls)
        if price.booking_total_vnd is None:
            details.update(unit=price.price_unit, unit_min=floor(price.price_min), unit_max=ceil(price.price_max))
    return details


def area_meal_rate(records, metadata):
    """Median range of comparable per-person meal prices, one sample per venue name.

    Drinks, snacks and whole-table prices use other units and are left out.
    """
    samples = {}
    for record in sorted(records, key=lambda row: row.place_id):
        published = read_published_price(record)
        row = metadata.get(record.place_id)
        profiled = _profile(record, row, published[0])
        if profiled[1] != 'meal':
            continue
        price = _price(record, row, profiled, published, adults=1, children=0, ages=(),
                       nights=None, rooms=(), visit_date=None)
        if price.price_unit == Unit.MEAL and price.booking_total_vnd is None and price.price_min:
            samples.setdefault(place_key(record.name), (price.price_min, price.price_max))
    if len(samples) < MINIMUM_AREA_SAMPLES:
        return len(samples), None, None
    return (len(samples), floor(median(low for low, _ in samples.values())),
            ceil(median(high for _, high in samples.values())))


def total_items(items, purchase_keys):
    """Charge a shared ticket once. Return items, full total and known subtotal."""
    charged, priced, linked = {}, [], []
    for item, key in zip(items, purchase_keys):
        if key and key in charged:
            item = item.model_copy(update={'shared_with': charged[key]})
        elif item.total_min is not None:
            priced.append(item)
            if key:
                charged[key] = item.name
        linked.append(item)
    known = ((sum(item.total_min for item in priced), sum(item.total_max for item in priced))
             if priced else (None, None))
    complete = all(item.status == 'PRICED' for item in linked)
    return linked, known if complete else (None, None), known
