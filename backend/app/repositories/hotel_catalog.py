"""Read room-night estimates for the standalone PlanningHotel contract."""
from collections.abc import Mapping

from pydantic import ValidationError
from sqlalchemy import text

from shared.contracts import HotelStayEvidence, PlanningHotel


HOTEL_CANDIDATES = text("""
    SELECT place_id, name, latitude, longitude, price
    FROM public.places
    WHERE area_id = :area_id AND category = 'hotel'
      AND primary_taxonomy = 'hotel' AND business_status = 'OPERATIONAL'
      AND NOT (place_id = ANY(CAST(:excluded AS text[])))
      AND NOT (COALESCE(google_place_id, '') = ANY(CAST(:excluded AS text[])))
      AND jsonb_typeof(price -> 'hotel_budget') = 'object'
    ORDER BY place_id
""")


def hotel_stay_evidence(price):
    budget = price.get("hotel_budget") if isinstance(price, Mapping) else None
    if not isinstance(budget, Mapping):
        return None
    defaults, policy = budget.get("planning_defaults"), budget.get("check_in_policy")
    if not isinstance(defaults, Mapping) or not isinstance(policy, Mapping):
        return None
    try:
        return HotelStayEvidence(
            check_in=defaults.get("check_in"), check_out=defaults.get("check_out"),
            check_in_policy=policy.get("status"),
            schedule_basis=defaults.get("status"),
            check_in_source_url=budget.get("check_in_policy_source_url"),
            breakfast_included=budget.get("breakfast_included"),
            breakfast_start=defaults.get("breakfast_start"), breakfast_end=defaults.get("breakfast_end"),
            breakfast_duration_minutes=defaults.get("breakfast_duration_minutes"),
            service_minutes=budget.get("hotel_service_minutes"),
            service_minutes_source=budget.get("hotel_service_minutes_source"),
            check_in_until=policy.get("check_in_until"), check_out_from=policy.get("check_out_from"),
        )
    except ValidationError:
        return None


def planning_hotel(row):
    """Use the catalog's explicit planning defaults and one-room estimate."""
    price = row["price"]
    budget = price.get("hotel_budget") if isinstance(price, Mapping) else None
    if not isinstance(budget, Mapping) or budget.get("unit") != "VND_PER_ROOM_NIGHT":
        raise ValueError(f"{row['place_id']}: missing hotel room-night estimate")
    minimum, maximum, nightly = price.get("min"), price.get("max"), budget.get("nightly_cost_vnd")
    if (price.get("currency") != "VND" or price.get("price_status") != "ESTIMATED"
            or any(type(value) is not int for value in (minimum, maximum, nightly))
            or not 0 < minimum <= nightly <= maximum):
        raise ValueError(f"{row['place_id']}: invalid hotel price range")
    defaults = budget.get("planning_defaults")
    if not isinstance(defaults, Mapping):
        raise ValueError(f"{row['place_id']}: missing hotel planning defaults")
    if defaults.get("breakfast_included") is True and budget.get("breakfast_included") is not True:
        raise ValueError(f"{row['place_id']}: breakfast inclusion lacks rate evidence")
    fields = ("score", "check_in", "check_out", "breakfast_included", "breakfast_start",
              "breakfast_end", "breakfast_duration_minutes")
    try:
        return PlanningHotel.model_validate({
            **{field: defaults.get(field) for field in fields},
            **{field: row[field] for field in ("place_id", "name", "latitude", "longitude")},
            "nightly_cost": nightly,
            "currency": price["currency"],
        })
    except ValidationError as exc:
        raise ValueError(f"{row['place_id']}: invalid PlanningHotel fields") from exc
