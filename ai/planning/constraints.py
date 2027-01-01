"""Input semantics shared by adapters, independent of CP-SAT."""
from decimal import Decimal, ROUND_FLOOR

from ai.agents.recommendation.availability import opening_intervals
from shared.transport import transport_mode
from shared.budget_scope import PLANNING_COST_CATEGORIES, budget_category, category_selected
from shared.contracts import clock_minutes
from shared.planning_endpoints import VIRTUAL_END, VIRTUAL_IDS, VIRTUAL_START
from shared.taxonomy import LEGACY_DINING as DINING_TYPES
from ai.planning.meal_requirements import MEAL_POLICY
CAFE_TYPES = frozenset({"cafe", "scenic_cafe"})
MEALS = {role: (meal.start, meal.end, meal.duration_minutes) for role, meal in MEAL_POLICY.items()}
MISSED_MEAL_WEIGHT = 2
REPEATED_RESTAURANT_WEIGHT = .65


def map_only(place):
    if place.location.road_access is not None:
        return False
    # Some beaches on islands have no "island" tag. Don't infer this from a boat tour category alone.
    return "island" in place.types or place.place_id in {
        "curated-nha_trang-1aeda15f3cf6",  # Bãi Tranh
        "curated-nha_trang-2226658bbb8d",  # Hòn Miễu
        "curated-nha_trang-621d985e7ab0",  # Hòn Khô
        "curated-nha_trang-b2ac695cdbef",  # Điệp Sơn
        # Older snapshots have only the geographic marker for these bays.
        "curated-nha_trang-02f76cb310d2",  # Vịnh Vân Phong
        "curated-nha_trang-27ddb9849192",  # Vịnh Nha Trang
        "curated-nha_trang-e361dbcd55ae",  # Vịnh Ninh Vân
    }


def is_restaurant(place):
    if place.activity_role is not None:
        return place.activity_role == "meal"
    return bool(DINING_TYPES.intersection([place.primary_taxonomy] if place.primary_taxonomy else place.types))


def meal_score(place, meal):
    return place.score_places if place.meal_scores is None else place.meal_scores.get(meal)


def transport_mode_allowed(day, mode):
    def canonical(value):
        return transport_mode(value) or value.casefold().strip()

    return not day.transport_mode.is_hard or canonical(mode) in map(canonical, day.transport_mode.value)


def opening_windows(hours, day, *, always_open=False):
    return opening_intervals(hours, day.isoweekday() if day else None, 0, 1440,
                             local_date=day, always_open=always_open)


def budget_limit(budget):
    if budget.amount is None:
        return None
    return int((Decimal(budget.amount) * (100 + Decimal(str(budget.max_overrun_percent))) / 100)
               .to_integral_value(rounding=ROUND_FLOOR))


def room_midpoints_twice(p):
    """Twice the expected stay cost of rooms with a price range, where spending has a target."""
    if not p.budget.amount or p.optimization.budget_profile != "utilization" or p.optimization.target_budget_percent is not None:
        return {}
    return {h.place_id: p.hotel_nights * (h.room_rate.group_per_night.min + h.room_rate.group_per_night.max)
            for h in p.hotel_candidates if h.room_rate is not None}


def budget_target_twice(planning_input):
    amount = planning_input.budget.amount
    percent = planning_input.optimization.target_budget_percent
    return 2 * (amount * percent // 100) if amount is not None and percent is not None else None


def spending_floor(amount):
    """The share of an amount that a plan should spend. Beyond it, more spending has no value."""
    return 9 * amount // 10


def budget_floor_twice(planning_input):
    amount = planning_input.budget.amount
    # Costs are expressed in half VND. The first representable value above
    # the floor is one unit beyond the integer part of twice that threshold.
    return spending_floor(2 * amount) + 1 if amount else None


def cost_group(kind, visit_category=None):
    if kind == "visit":
        return "food" if visit_category == "food" else "activities"
    return {"meal": "food", "hotel_breakfast": "food", "check_in": "accommodation",
            "check_out": "accommodation"}[kind]


def cost_in_scope(budget, group):
    category = budget_category(group) or group
    return category_selected(budget, category)


def legacy_transport_rate(p):
    if p.travel_cost_per_km is not None and cost_in_scope(p.budget, "local_transport"):
        return p.travel_cost_per_km
    return None


def budget_cost_categories(p):
    categories = [category for category in PLANNING_COST_CATEGORIES if cost_in_scope(p.budget, category)]
    if legacy_transport_rate(p) is not None:
        categories.append("local_transport")
    return categories


def pass_by_place(p):
    return {key: ticket for ticket in p.shared_passes for key in ticket.place_ids}


def covered_by_pass(ticket, day, bought):
    """Whether an earlier purchase covers this visit. Otherwise record the purchase in ``bought``.

    Call it in visit order. ``day`` counts from the start of the trip.
    """
    if ticket is None:
        return False
    if ticket.product_key in bought and day < bought[ticket.product_key] + ticket.valid_days:
        return True
    bought[ticket.product_key] = day
    return False


def add_pass_purchases(model, ticket, used_days):
    """CP form of ``covered_by_pass``: one purchase variable per day, fixed by the used days.

    ``used_days`` holds the presence variables of covered visits for each day.
    """
    span, buys = ticket.valid_days, []
    for day, visits in enumerate(used_days):
        used, buy = model.new_bool_var(""), model.new_bool_var("")
        model.add_max_equality(used, visits or [0])
        model.add(buy <= used)
        buys.append(buy)
        window = sum(buys[max(0, day-span+1):])
        model.add(window <= 1)
        model.add(window >= used)
    return buys


def money_status(low, high, *, estimated_free=False):
    if low == high == 0:
        return "ESTIMATED_FREE" if estimated_free else "VERIFIED_FREE"
    return "ESTIMATED"


def activity_cost_status(p, place_id, kind, low, high):
    snapshot = p.price_snapshots.get(place_id)
    if snapshot is not None:
        estimated_free = kind in {"visit", "meal", "check_in"} and snapshot.evaluated_status == "ESTIMATED_FREE"
    else:
        estimated_free = (
            kind in {"visit", "meal"} and any(place.place_id == place_id and place.price_status == "ESTIMATED_FREE"
                                             for place in p.candidate_places)
        )
    return money_status(low, high, estimated_free=estimated_free)


def unlimited_cost_reference(p):
    """Safe, deterministic normalization envelope; never a spending limit."""
    meal_slots = sum(len(d.meal_windows) for d in p.time_constraints.days)
    visits = [place for place in p.candidate_places if not is_restaurant(place)]
    restaurants = [place for place in p.candidate_places if is_restaurant(place)]
    # Every venue at its own full price stays an upper bound when tickets are shared.
    total = sum(place.estimated_total_cost.max for place in visits
                if cost_in_scope(p.budget, cost_group("visit", place.budget_category)))
    if cost_in_scope(p.budget, "food"):
        total += meal_slots * max((r.estimated_total_cost.max for r in restaurants), default=0)
    if cost_in_scope(p.budget, "accommodation"):
        total += max((h.nightly_cost for h in p.hotel_candidates), default=0) * p.hotel_nights
    if (rate := legacy_transport_rate(p)) is not None:
        meters = max((max(row, default=0) for row in p.travel_distance_matrix.values), default=0)
        edge_max = (meters * rate+999)//1000
        total += edge_max * (len(visits)+meal_slots+(2 if p.hotel_candidates else 0)+len(p.time_constraints.days))
    return total


def clock(value):
    if not 0 <= value < 1440:
        raise ValueError("Clock lies outside the supported local day")
    return f"{value // 60:02}:{value % 60:02}"
