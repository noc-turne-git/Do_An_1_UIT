"""Evaluate recurring opening intervals in destination-local clock time."""
from shared.contracts import clock_minutes

DAY = 1440
WEEK = 7 * DAY


def longest_overlap(hours, weekday, start, end, *, local_date=None, always_open=False):
    start = clock_minutes(start)
    end = clock_minutes(end)
    if end < start:
        end += DAY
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
    longest = 0
    left = right = start
    for a, b in sorted(overlaps):
        if a > right:
            left = a
        right = max(right, b)
        longest = max(longest, right - left)
    return longest


def availability(place, days, duration):
    if place.always_open and not place.opening_hours.special_hours:
        return 1.
    if not place.hours_known or duration is None or duration <= 0:
        return .5
    return sum(longest_overlap(place.opening_hours, day.date.isoweekday(),
                               day.activity_window.start.value, day.activity_window.end.value,
                               local_date=day.date, always_open=place.always_open)
               >= duration for day in days) / len(days)
