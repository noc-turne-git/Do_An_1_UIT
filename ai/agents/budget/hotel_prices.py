"""Project indicative hotel catalog rates onto Agent C's room-night contract."""
from hashlib import sha256
import json
from typing import Literal

from pydantic import BaseModel, Field, StrictBool, StrictInt, ValidationError

from .contracts import PositiveCount, PriceStatus, PublishedPrice, PublishedRate, PublishedResolution, Unit


HOTEL_RATE_VERSION = "hotel-room-night-1"


def has_room_night_evidence(item):
    return (item.candidate.hotel_stay is not None and bool(item.room_occupancies)
            and item.price_status != PriceStatus.UNKNOWN and item.booking_total_vnd is not None
            and item.booking_max_total_vnd is not None and item.published_price is not None
            and item.published_price.default_rate.unit == Unit.ROOM_NIGHT)


def charged_rooms(published, rooms):
    """Reference rooms to charge. A larger room without its own rate costs as many as its guests fill."""
    capacity = published.hotel_reference_occupancy
    if not capacity or not rooms or max(rooms) > max(capacity, published.hotel_max_occupancy or 0):
        return 0
    return sum(-(-guests // capacity) for guests in rooms)


def room_occupancies(party_size, capacity, requirement, largest=None):
    """Allocate rooms at the reference capacity. A requested split may use the hotel's largest room."""
    if capacity and requirement and largest:
        capacity = max(capacity, largest)
    if not party_size or not capacity or (requirement and not requirement.fits_party(party_size)):
        return ()
    if requirement and requirement.occupancies:
        return requirement.occupancies if max(requirement.occupancies) <= capacity else ()
    if requirement:
        count = requirement.room_count
        size, extra = divmod(party_size, count)
        if size + bool(extra) > capacity:
            return ()
        return (size + 1,) * extra + (size,) * (count - extra)
    full, remaining = divmod(party_size, capacity)
    return (capacity,) * full + ((remaining,) if remaining else ())


class HotelRoomRate(BaseModel):
    unit: Literal["VND_PER_ROOM_NIGHT"]
    reference_occupancy: PositiveCount
    reference_room_type: str = Field(min_length=1)
    nightly_cost_vnd: PositiveCount
    confidence: Literal["LOW", "MEDIUM", "HIGH"]
    source_urls: list[str] = Field(min_length=1)
    method: str = Field(min_length=1)
    note: str = Field(min_length=1)
    tax_included: StrictBool | None = None
    breakfast_included: StrictBool | None = None


class HotelRoom(BaseModel):
    name: str = Field(min_length=1)
    max_occupancy_estimate: PositiveCount | None = None


class RoomProfile(BaseModel):
    rooms: list[HotelRoom] = Field(default_factory=list)


class HotelPrice(BaseModel):
    min: StrictInt
    max: StrictInt
    currency: Literal["VND"]
    price_status: Literal["ESTIMATED"]
    hotel_budget: HotelRoomRate
    room_profile: RoomProfile | None = None


def read_hotel_rate(raw):
    try:
        price = HotelPrice.model_validate(raw)
        rate = price.hotel_budget
        if not 0 < price.min <= rate.nightly_cost_vnd <= price.max:
            return None
        conditions = [rate.note, f"Reference room: {rate.reference_room_type}, {rate.reference_occupancy} guests.",
                      "Planning estimate only. Availability, stay-date rates and supplements are unconfirmed."]
        rooms = [room for room in (price.room_profile.rooms if price.room_profile else ())
                 if room.max_occupancy_estimate]
        largest = max((room.max_occupancy_estimate for room in rooms), default=None)
        if largest and largest > rate.reference_occupancy:
            names = sorted({room.name for room in rooms if room.max_occupancy_estimate == largest})
            conditions.append(f"Largest listed room: {names[0]}, {largest} guests. No separate rate is published.")
        else:
            largest = None
        if rate.tax_included is None:
            conditions.append("Tax inclusion is unconfirmed.")
        # Use the observation digest so price facts expire when source evidence changes.
        return PublishedPrice(
            schema_version=1, dataset_sha256=sha256(json.dumps(raw, sort_keys=True).encode()).hexdigest(),
            normalization_version=HOTEL_RATE_VERSION, snapshot_as_of="catalog_observation",
            audit_cohort="hotel_import",
            hotel_reference_occupancy=rate.reference_occupancy, hotel_max_occupancy=largest,
            default_rate=PublishedRate(
                min_vnd=price.min, max_vnd=price.max, currency=price.currency, unit=rate.unit,
                service_scope="lodging_night", price_status=price.price_status, confidence=rate.confidence,
                evidence_type=rate.method, source_urls=rate.source_urls, references=[], reason=rate.note,
                conditions=" ".join(conditions), requires_conditions=False, shared_cost_key=None,
                catalog_warning="hotel_estimate_inventory_unconfirmed",
            ),
            resolution=PublishedResolution(
                route="DIRECT", llm_estimation_policy="NEVER", shared_cost_key_candidate=None,
                reported_scope="lodging_night", target_unit=Unit.NIGHT, note=rate.note, conditional_rates=[],
                calculation={}, normalized_conditions=conditions, normalized_source_urls=rate.source_urls,
                review_source_urls=[], same_place_sample_conditions=[],
            ),
        )
    except ValidationError:
        return None
