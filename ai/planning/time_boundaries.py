"""Use the trip's local arrival and departure to bound activity windows."""
from zoneinfo import ZoneInfo

from shared.contracts import TimeConstraints, clock_minutes


def local_boundaries(trip, timezone):
    zone = ZoneInfo(timezone)
    return tuple(boundary.datetime.astimezone(zone) if boundary.datetime else None
                 for boundary in (trip.arrival, trip.departure))


def _minutes(value, *, round_up=False):
    return value.hour * 60 + value.minute + int(round_up and bool(value.second or value.microsecond))


def effective_minutes(day, arrival, departure, *, total_days=None):
    window = day.activity_window
    start, end = clock_minutes(window.start.value), clock_minutes(window.end.value)
    if day.date is None:
        if arrival and day.day == 1:
            start = max(start, _minutes(arrival, round_up=True))
        if departure and day.day == total_days:
            end = min(end, _minutes(departure))
        return start, end
    if arrival:
        if day.date < arrival.date():
            start = 1440
        elif day.date == arrival.date():
            start = max(start, _minutes(arrival, round_up=True))
    if departure:
        if day.date > departure.date():
            end = 0
        elif day.date == departure.date():
            end = min(end, _minutes(departure))
    return start, end


def _clock(minute):
    return f"{minute // 60:02}:{minute % 60:02}"


def clip_time_constraints(request, times):
    from ai.planning.constraint_planner import ConstraintPlanningError, PlannerIssue
    from ai.planning.meal_requirements import clipped_meal
    from ai.planning.scheduling_policy import day_bounds

    trip = request.trip
    if not (trip.arrival.datetime or trip.departure.datetime):
        return times
    arrival, departure = local_boundaries(trip, trip.timezone or "UTC")
    boundaries = tuple((name, value, day) for name, value, day in (
        ("arrival", arrival, times.days[0].date), ("departure", departure, times.days[-1].date),
    ) if value is not None)
    issues = [PlannerIssue(code="trip_boundary_conflict", fields=[f"trip.{name}.datetime"],
                           message=f"{name} falls on a different local date")
              for name, value, day in boundaries if day is not None and value.date() != day]
    if issues:
        raise ConstraintPlanningError(issues)
    projections = []
    for day in times.days:
        start, end = effective_minutes(day, arrival, departure, total_days=len(times.days))
        window = day.activity_window
        arrival_day = arrival is not None and (arrival.date() == day.date or day.date is None and day.day == 1)
        departure_day = departure is not None and (departure.date() == day.date or day.date is None and day.day == len(times.days))
        hard_arrival = (arrival_day
                        and request.meta.field_sources.get("trip.arrival.datetime") == "user")
        hard_departure = (departure_day
                          and request.meta.field_sources.get("trip.departure.datetime") == "user")
        if hard_departure and not window.end.is_hard:
            end = _minutes(departure)
        available_start, available_end = day_bounds(day)
        if hard_departure and not window.start.is_hard and _minutes(departure) <= available_start:
            available_start = start = 0
        if hard_arrival and not window.end.is_hard and _minutes(arrival) >= available_end:
            available_end = end = 1439
        if arrival_day:
            available_start = max(available_start, _minutes(arrival, round_up=True))
        if departure_day:
            available_end = (_minutes(departure) if hard_departure and not window.end.is_hard
                             else min(available_end, _minutes(departure)))
        start, end = max(start, available_start), min(end, available_end)
        if hard_arrival and not window.start.is_hard:
            start = available_start
        if hard_departure and not window.end.is_hard:
            end = available_end
        fields = [f"trip.{name}.datetime" for name, applies in
                  (("arrival", arrival_day), ("departure", departure_day)) if applies]
        if start >= end and fields:
            issues.append(PlannerIssue(code="trip_boundary_conflict", fields=fields, day=day.day,
                                       message="Trip boundary leaves no usable activity window"))
            continue
        activity = {
            "start": {"value": _clock(start), "is_hard": window.start.is_hard or hard_arrival},
            "end": {"value": _clock(end), "is_hard": window.end.is_hard or hard_departure},
        }
        meals = []
        for meal in day.meal_windows:
            left, right = max(start, clock_minutes(meal.start)), min(end, clock_minutes(meal.end))
            if left <= right and right - left >= meal.duration_minutes:
                meals.append(clipped_meal(meal, _clock(left), _clock(right)))
            elif meal.required:
                issues.append(PlannerIssue(code="trip_boundary_conflict", fields=fields, day=day.day,
                                           message=f"Trip boundary conflicts with required {meal.type}"))
        projections.append(day.model_dump() | {"activity_window": activity, "meal_windows": meals,
                           "availability": {'start': _clock(available_start), 'end': _clock(available_end)}})
    if issues:
        raise ConstraintPlanningError(issues)
    return TimeConstraints.model_validate(times.model_dump() | {"days": projections})
