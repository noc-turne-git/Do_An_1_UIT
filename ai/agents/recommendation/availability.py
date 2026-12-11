"""Evaluate recurring opening intervals in destination-local clock time."""
from shared.contracts import clock_minutes

DAY = 1440
WEEK = 7 * DAY


def longest_overlap(hours, weekday, start, end):
    start = (weekday - 1) * DAY + clock_minutes(start)
    end = (weekday - 1) * DAY + clock_minutes(end)
    if end < start:
        end += DAY
    overlaps = []
    for period in hours.weekly_schedule:
        if period.is_closed or period.open is None or period.close is None:
            continue
        left = (period.weekday - 1) * DAY + clock_minutes(period.open)
        right = (period.weekday - 1) * DAY + clock_minutes(period.close)
        if right <= left:
            right += DAY
        for shift in (-WEEK, 0, WEEK):
            a, b = max(start, left + shift), min(end, right + shift)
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
    if place.always_open:
        return 1.
    if not place.hours_known or duration is None or duration <= 0:
        return .5
    return sum(longest_overlap(place.opening_hours, day.date.isoweekday(),
                               day.activity_window.start.value, day.activity_window.end.value)
               >= duration for day in days) / len(days)
