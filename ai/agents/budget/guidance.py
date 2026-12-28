"""Soft spending guidance derived from demand and comparable catalog prices."""
from collections import Counter, defaultdict
from statistics import median, median_low

from shared.contracts import BudgetGuidance, BudgetRoleGuidance, CostRange

from .contracts import Group
from .coverage import availability, usable_price
from .demand import GROUP_BY_CATEGORY
from .prices import needs_boat_transit, requires_shared_purchase


def role_supply(data, profiles, prices, meal_roles, excluded):
    supply = defaultdict(list)
    for place in data.places:
        key = place.place_id
        group, role, unit = profiles[key]
        price = prices[key]
        if (key in excluded or group == Group.TRANSPORT or requires_shared_purchase(price) or needs_boat_transit(price)
                or not any(availability(place, day.date, None, 0) != "UNAVAILABLE"
                           for day in data.time_constraints.days)):
            continue
        roles = meal_roles[key] if role == "meal" else [role]
        comparable = usable_price(price) and (price.comparison_unit or price.price_unit) == unit
        midpoint = (price.price_min + price.price_max) / 2 if comparable else None
        for role in roles:
            supply[group, role].append(midpoint)
    return supply


def typical_price(values):
    """Median paid price. Free venues only set it when nothing in the pool is paid."""
    return int(median([value for value in values if value > 0] or values))


def demand_costs(supply, grouped_roles, counts):
    estimates = {}
    for group, roles in grouped_roles.items():
        observed = [[value for value in supply[group, role] if value is not None] for role in roles]
        if observed and all(observed):
            estimates[group] = sum(typical_price(values) * counts[role]
                                   for role, values in zip(roles, observed, strict=True))
    return estimates


def build_guidance(profile, context, budgets, references, supply):
    categories = {group: category for category, group in GROUP_BY_CATEGORY.items()}
    amount = context.total_group
    target = None
    if amount is not None:
        target = CostRange(min=(9 * amount + 9) // 10 if profile == "utilization" else 0, max=amount)
    roles = []
    for reference in references:
        upper = reference.reference_budget
        if upper is None:
            continue
        pool = supply[reference.group, reference.role]
        priced = [value for value in pool if value is not None]
        lower = min(upper, int(median_low(priced))) if priced else 0
        bands = Counter("below_band" if value < lower else "above_band" if value > upper else "within_band"
                        for value in priced)
        roles.append(BudgetRoleGuidance(
            category=categories[reference.group], role=reference.role, unit=reference.price_unit,
            reference_per_person_vnd=CostRange(min=lower, max=upper), demand_count=reference.count,
            below_band=bands["below_band"], within_band=bands["within_band"], above_band=bands["above_band"],
            unpriced=len(pool) - len(priced),
        ))
    return BudgetGuidance(
        profile=profile, target_group_vnd=target,
        category_reference_per_person_vnd={categories[group]: budgets[group] for group in context.groups}
        if amount is not None else {}, roles=roles,
    )
