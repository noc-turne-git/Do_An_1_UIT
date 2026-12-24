"""Evaluate recurring opening intervals in destination-local clock time."""
from shared.contracts import clock_minutes
from ai.planning.scheduling_policy import day_bounds

DAY = 1440
WEEK = 7 * DAY


def opening_intervals(hours, weekday, start, end, *, local_date=None, always_open=False):
    if weekday is None:
        # With no travel date, use possible recurring hours, never a guessed weekday
        # or a dated exception. Calendar availability remains provisional.
        # Keep alternatives separate: adjacent hours on different weekdays
        # are not evidence of one continuous service interval.
        return sorted({interval for number in range(1, 8) for interval in opening_intervals(
            hours, number, start, end, always_open=always_open)})
    overrides = {}
    if local_date is not None:
        for period in hours.special_hours:
            overrides.setdefault((period.date - local_date).days, []).append(period)
    overlaps = []
    for offset in (-1, 0, 1):
        day = (weekday - 1 + offset) % 7 + 1
        periods = overrides.get(offset)
        if periods is None:
            if always_open:
                a, b = max(start, offset * DAY), min(end, (offset + 1) * DAY)
                if a < b:
                    overlaps.append((a, b))
                continue
            periods = [p for p in hours.weekly_schedule if p.weekday == day]
        for period in periods:
            if period.is_closed or period.open is None or period.close is None:
                continue
            left = offset * DAY + clock_minutes(period.open)
            right = offset * DAY + clock_minutes(period.close)
            if right <= left:
                right += DAY
            if offset + 1 in overrides:
                right = min(right, (offset + 1) * DAY)
            a, b = max(start, left), min(end, right)
            if a < b:
                overlaps.append((a, b))
    merged = []
    for a, b in sorted(overlaps):
        if not merged or a > merged[-1][1]:
            merged.append((a, b))
        else:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
    return merged


def longest_overlap(hours, weekday, start, end, *, local_date=None, always_open=False):
    start, end = clock_minutes(start), clock_minutes(end)
    if end < start:
        end += DAY
    return max((b - a for a, b in opening_intervals(
        hours, weekday, start, end, local_date=local_date, always_open=always_open
    )), default=0)


def availability(place, days, duration):
    if place.always_open and not place.opening_hours.special_hours:
        return 1.
    if not place.hours_known or duration is None or duration <= 0:
        return .5
    return sum(longest_overlap(place.opening_hours, day.date.isoweekday() if day.date else None,
                               day.activity_window.start.value, day.activity_window.end.value,
                               local_date=day.date, always_open=place.always_open)
               >= duration for day in days) / len(days)


def fits_operational_day(place, days, duration):
    if not place.hours_known and not place.always_open:
        return True
    return any(close - open_ >= duration
               for day in days
               for open_, close in opening_intervals(
                   place.opening_hours, day.date.isoweekday() if day.date else None, *day_bounds(day),
                   local_date=day.date, always_open=place.always_open))
