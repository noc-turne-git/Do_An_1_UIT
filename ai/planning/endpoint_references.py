"""Resolve user-specified day boundaries against canonical place evidence."""
from ai.planning.place_references import match_place_references
from shared.planning_endpoints import VIRTUAL_IDS
from shared.errors import ApplicationError


def resolve_endpoint_days(request, times, places):
    daily = {pref.day: pref for pref in request.daily_preferences}
    arrival = request.trip.arrival.location
    departure = request.trip.departure.location
    refs = [arrival, departure]
    refs.extend(value for pref in daily.values() for value in (pref.start_location, pref.end_location))
    matches = match_place_references([value.strip() for value in refs if value and value.strip()], places)

    def resolve(value, current):
        if not value or not value.strip():
            return current
        ref = value.strip()
        if ref in VIRTUAL_IDS:
            raise ApplicationError("invalid_day_endpoint", f"Reserved endpoint ID: {ref}")
        ids = matches[ref]
        if current in ids:
            return current
        if len(ids) > 1:
            raise ApplicationError("ambiguous_day_endpoint", f"Multiple places match endpoint {ref}")
        if ids:
            return ids[0]
        # An upstream resolved ID can identify an endpoint that is outside the candidate pool.
        return current if current and current not in VIRTUAL_IDS else ref

    days = []
    for day in times.days:
        pref = daily.get(day.day)
        start = (pref.start_location if pref else None) or (arrival if day.day == 1 else None)
        end = (pref.end_location if pref else None) or (departure if day.day == len(times.days) else None)
        days.append(day.model_copy(update={
            "start_location_id": resolve(start, day.start_location_id),
            "end_location_id": resolve(end, day.end_location_id),
        }))
    return times.model_copy(update={"days": days})
