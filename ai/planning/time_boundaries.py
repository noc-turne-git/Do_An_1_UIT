"""Use the trip's local arrival and departure to bound activity windows."""
from zoneinfo import ZoneInfo

from shared.contracts import TimeConstraints, clock_minutes


def local_boundaries(trip, timezone):
    zone = ZoneInfo(timezone)
    return tuple(boundary.datetime.astimezone(zone) if boundary.datetime else None
                 for boundary in (trip.arrival, trip.departure))


def effective_minutes(day, arrival, departure):
    window = day.activity_window
    start, end = clock_minutes(window.start.value), clock_minutes(window.end.value)
    if arrival:
        if day.date < arrival.date():
            start = 1440
        elif day.date == arrival.date():
            start = max(start, arrival.hour * 60 + arrival.minute + bool(arrival.second or arrival.microsecond))
    if departure:
        if day.date > departure.date():
            end = 0
        elif day.date == departure.date():
            end = min(end, departure.hour * 60 + departure.minute)
    return start, end


def _clock(minute):
    return f"{minute // 60:02}:{minute % 60:02}"


def clip_time_constraints(request, times):
    from ai.planning.constraint_planner import ConstraintPlanningError, PlannerIssue

    trip = request.trip
    if not (trip.arrival.datetime or trip.departure.datetime):
        return times
    arrival, departure = local_boundaries(trip, trip.timezone or "UTC")
    boundaries = tuple((name, value, day) for name, value, day in (
        ("arrival", arrival, times.days[0].date), ("departure", departure, times.days[-1].date),
    ) if value is not None)
    issues = [PlannerIssue(code="trip_boundary_conflict", fields=[f"trip.{name}.datetime"],
                           message=f"{name} falls on a different local date")
              for name, value, day in boundaries if value.date() != day]
    if issues:
        raise ConstraintPlanningError(issues)
    projections = []
    for day in times.days:
        start, end = effective_minutes(day, arrival, departure)
        fields = [f"trip.{name}.datetime" for name, value, _ in boundaries if value.date() == day.date]
        if start >= end and fields:
            issues.append(PlannerIssue(code="trip_boundary_conflict", fields=fields, day=day.day,
                                       message="Trip boundary leaves no usable activity window"))
            continue
        activity = day.activity_window.model_dump()
        if start > clock_minutes(day.activity_window.start.value):
            activity["start"] = {
                "value": _clock(start),
                "is_hard": day.activity_window.start.is_hard
                or request.meta.field_sources.get("trip.arrival.datetime") == "user",
            }
        if end < clock_minutes(day.activity_window.end.value):
            activity["end"] = {
                "value": _clock(end),
                "is_hard": day.activity_window.end.is_hard
                or request.meta.field_sources.get("trip.departure.datetime") == "user",
            }
        meals = []
        for meal in day.meal_windows:
            left, right = max(start, clock_minutes(meal.start)), min(end, clock_minutes(meal.end))
            if left <= right and right - left >= meal.duration_minutes:
                meals.append(meal.model_copy(update={"start": _clock(left), "end": _clock(right)}))
            elif meal.required:
                issues.append(PlannerIssue(code="trip_boundary_conflict", fields=fields, day=day.day,
                                           message=f"Trip boundary conflicts with required {meal.type}"))
        projections.append(day.model_dump() | {"activity_window": activity, "meal_windows": meals})
    if issues:
        raise ConstraintPlanningError(issues)
    return TimeConstraints.model_validate(times.model_dump() | {"days": projections})
