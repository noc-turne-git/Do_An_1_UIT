"""Visit requirements and accepted-itinerary rules shared by the solver and the validator.

This module holds data rules only. The solver turns them into constraints and the
validator checks the finished itinerary against them on its own.
"""
from fractions import Fraction

from shared.contracts import clock_minutes

SLOT_BOUNDS = {"morning": (0, 719), "afternoon": (720, 1079), "evening": (1080, 1439)}

# Utility cost of departing from the accepted itinerary. One needless change costs more
# than the quality an optional swap can gain. Days with new settings may adapt freely.
ACTIVITY_CHANGE = Fraction(1)
ADAPTED_ACTIVITY_CHANGE = Fraction(1, 50)
TIME_SHIFT_PER_MINUTE = Fraction(1, 600)
HOTEL_CHANGE = Fraction(2)
LOST_MEAL = Fraction(10)
UNMET_PREFERRED_VISIT = Fraction(3)


def requested_duration(planning_input, place_id):
    return next((item.duration_minutes for item in planning_input.visit_requirements
                 if item.place_id == place_id and item.duration_minutes is not None), None)


def start_bounds(requirement, duration):
    """Inclusive bounds for the start of a visit with this duration."""
    low, high = SLOT_BOUNDS.get(requirement.time_slot, (0, 1439))
    if requirement.earliest_start:
        low = max(low, clock_minutes(requirement.earliest_start))
    if requirement.latest_start:
        high = min(high, clock_minutes(requirement.latest_start))
    if requirement.latest_end:
        high = min(high, clock_minutes(requirement.latest_end) - duration)
    return low, high


def matches_target(requirement, place_id, tags):
    if requirement.place_reference is not None:
        return requirement.place_id is not None and requirement.place_id == place_id
    return (requirement.taxonomy or requirement.service_tag) in tags


def matches_visit(requirement, day, place_id, tags):
    return requirement.day in (None, day) and matches_target(requirement, place_id, tags)


def slot_key(item):
    return item.day, item.place_id, item.kind, item.meal_type


def replacement_groups(baseline):
    """Unnamed swaps that accept the same venues, with how many new ones they need."""
    groups = {}
    for item in baseline.replacements:
        if item.with_place_id is None:
            key = item.day, item.kind, item.meal_type, item.taxonomy, item.service_tag
            groups.setdefault(key, []).append(item)
    return groups


def fills_replacement(baseline, group, day, place_id, kind, meal_type, tags):
    """A new venue of the same activity type. Accepted or separately named venues do not count."""
    group_day, group_kind, group_meal, taxonomy, service_tag = group
    if (day, kind, meal_type) != (group_day, group_kind, group_meal):
        return False
    excluded = {item.place_id for item in baseline.activities if item.day == day and item.kind == kind}
    excluded.update(item.place_id for item in baseline.replacements)
    excluded.update(item.with_place_id for item in baseline.replacements)
    return place_id not in excluded and all(tag is None or tag in tags for tag in (taxonomy, service_tag))


def is_replaced(baseline, day, place_id, kind, meal_type):
    """A replaced attraction leaves the trip. A replaced restaurant only loses that meal."""
    return any(item.place_id == place_id and item.kind == kind
               and (kind == "visit" or (item.day, item.meal_type) == (day, meal_type))
               for item in baseline.replacements)


def baseline_meals(baseline):
    return {(item.day, item.meal_type) for item in [*baseline.activities, *baseline.replacements]
            if item.kind == "meal"}


def change_weight(baseline, day):
    return ADAPTED_ACTIVITY_CHANGE if day in baseline.adaptable_days else ACTIVITY_CHANGE
