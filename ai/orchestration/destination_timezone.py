"""Resolve the local clock before creating time constraints."""
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ai.agents.destination.catalog import AREA_CITIES, area_key, vietnam
from shared.contracts import TripRequest
from shared.errors import ApplicationError


VIETNAM_TIMEZONE = "Asia/Ho_Chi_Minh"


def timezone_or_none(value):
    if not isinstance(value, str):
        return None
    try:
        return ZoneInfo(value)
    except (ValueError, ZoneInfoNotFoundError):
        return None


def apply_destination_timezone(request, region):
    if timezone_or_none(request.trip.timezone):
        return request
    in_vietnam = vietnam(region.country) if region.country else area_key(region.city) in AREA_CITIES
    if not in_vietnam:
        raise ApplicationError("place_timezone_required", "Cần múi giờ IANA cho điểm đến đã chọn.")
    data = request.model_dump()
    data["trip"]["timezone"] = VIETNAM_TIMEZONE
    data["meta"]["field_sources"]["trip.timezone"] = "inferred"
    data["meta"].setdefault("field_decisions", {})["trip.timezone"] = "SPECIFIED"
    data["meta"]["field_confidences"]["trip.timezone"] = 1.0
    return TripRequest.model_validate(data)
