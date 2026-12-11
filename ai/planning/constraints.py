"""Input semantics shared by adapters, independent of CP-SAT."""
from decimal import Decimal, ROUND_FLOOR

from shared.contracts import clock_minutes

VIRTUAL_START = "__VIRTUAL_START__"
VIRTUAL_END = "__VIRTUAL_END__"
VIRTUAL_IDS = {VIRTUAL_START, VIRTUAL_END}
DINING_TYPES = frozenset({"local_food", "seafood_dining", "restaurant", "street_food"})
CAFE_TYPES = frozenset({"cafe", "scenic_cafe"})
MEALS = {"breakfast": ("06:30", "09:00", 30), "lunch": ("11:00", "13:30", 45),
         "dinner": ("17:30", "20:30", 45)}


def is_restaurant(place):
    return bool(DINING_TYPES.intersection(place.types))


def opening_windows(hours, day):
    special = [h for h in hours.special_hours if h.date == day]
    rows = special or [h for h in hours.weekly_schedule if h.weekday == day.isoweekday()]
    windows = []
    for row in rows:
        if row.is_closed:
            continue
        if row.open is None or row.close is None:
            raise ValueError("Unknown opening hours cannot be treated as always open")
        left, right = clock_minutes(row.open), clock_minutes(row.close)
        if left > right:
            raise ValueError("Overnight opening hours are not supported")
        windows.append((left, right))
    return windows


def budget_limit(budget):
    if budget.amount is None:
        return None
    return int((Decimal(budget.amount) * (100 + Decimal(str(budget.max_overrun_percent))) / 100)
               .to_integral_value(rounding=ROUND_FLOOR))


def cost_group(kind):
    return {"meal": "food", "hotel_breakfast": "food", "check_in": "accommodation",
            "check_out": "accommodation"}.get(kind, "activities")


def cost_in_scope(budget, group):
    aliases = {"activities": {"activities", "attractions", "sightseeing", "cafe", "admission", "tickets"},
               "food": {"food", "meals", "dining"}, "accommodation": {"accommodation", "hotel", "lodging"},
               "transport": {"transport", "transportation", "travel"}}
    names = aliases[group]
    return (not budget.includes or "all" in budget.includes or bool(names.intersection(budget.includes))) and not (
        "all" in budget.excludes or names.intersection(budget.excludes))


def money_status(low, high):
    return "VERIFIED_FREE" if low == high == 0 else "ESTIMATED"


def unlimited_cost_reference(p):
    """Safe, deterministic normalization envelope; never a spending limit."""
    meal_slots = sum(len(d.meal_windows) for d in p.time_constraints.days)
    visits = [place for place in p.candidate_places if not is_restaurant(place)]
    restaurants = [place for place in p.candidate_places if is_restaurant(place)]
    total = sum(place.estimated_total_cost.max for place in visits) if cost_in_scope(p.budget, "activities") else 0
    if cost_in_scope(p.budget, "food"):
        total += meal_slots * max((r.estimated_total_cost.max for r in restaurants), default=0)
    if cost_in_scope(p.budget, "accommodation"):
        total += max((h.nightly_cost for h in p.hotel_candidates), default=0) * p.hotel_nights
    if cost_in_scope(p.budget, "transport"):
        meters = max((max(row, default=0) for row in p.travel_distance_matrix.values), default=0)
        edge_max = (meters * p.travel_cost_per_km+999)//1000
        total += edge_max * (len(visits)+meal_slots+(2 if p.hotel_candidates else 0)+len(p.time_constraints.days))
    return total


def clock(value):
    if not 0 <= value < 1440:
        raise ValueError("Clock lies outside the supported local day")
    return f"{value // 60:02}:{value % 60:02}"
