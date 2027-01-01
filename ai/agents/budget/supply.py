"""Structured shortages of the candidate pool, for a later targeted search by Agent B.

Counts are necessary conditions, not a schedule: a pool without gaps can still
fail on time or distance.
"""
from collections import defaultdict
from math import ceil

from shared.contracts import CostRange

from .contracts import Group, SupplyGap, Unit
from .coverage import availability, usable_price
from .guidance import typical_price
from .prices import MEALS, needs_boat_transit, requires_shared_purchase

VISIT = "visit"


def _unusable(place, price, excluded, days):
    if place.place_id in excluded:
        return "excluded_by_request"
    if needs_boat_transit(price):
        return "boat_transit_time_unknown"
    if requires_shared_purchase(price):
        return "shared_ticket_unresolved"
    if not any(availability(place, day.date, None, 0) != "UNAVAILABLE" for day in days):
        return "closed"
    return None


def _top_total(items, needed):
    """Best expected spend per person for ``needed`` uses. One shared ticket counts once."""
    chosen, tickets = [], set()
    for amount, ticket in sorted(items, key=lambda item: -item[0]):
        if ticket and ticket in tickets:
            continue
        tickets.add(ticket)
        chosen.append(amount)
        if len(chosen) == needed:
            break
    return chosen


def supply_gaps(data, context, profiles, prices, meal_roles, excluded, counts, references, guidance):
    days = data.time_constraints.days
    pool, priced, unusable = defaultdict(list), defaultdict(list), defaultdict(dict)
    for place in data.places:
        key, price = place.place_id, prices[place.place_id]
        group, role, unit = profiles[key]
        if group == Group.TRANSPORT:
            continue
        roles = meal_roles[key] if role == "meal" else [VISIT if group == Group.SIGHTSEEING else role]
        reason = _unusable(place, price, excluded, days)
        for name in roles:
            if reason:
                unusable[group, name][key] = reason
                continue
            pool[group, name].append(key)
            if usable_price(price) and (price.comparison_unit or price.price_unit) == unit:
                priced[group, name].append(((price.price_min + price.price_max) / 2, price.shared_cost_key))

    demand = {}
    for role, count in counts.items():
        if not count:
            continue
        group = (Group.ACCOMMODATION if role == "night" else
                 Group.FOOD if role in (*MEALS, "snack", "cafe") else Group.SIGHTSEEING)
        name = VISIT if group == Group.SIGHTSEEING else role
        if group in context.groups:
            demand[group, name] = demand.get((group, name), 0) + count
    units = {role: ref.price_unit for ref in references for role in [
        VISIT if ref.group == Group.SIGHTSEEING else ref.role]}

    def gap(reason, slot, needed, available, missing, **details):
        group, role = slot
        return SupplyGap(reason=reason, group=group, role=role, price_unit=units.get(role, Unit.VISIT), needed=needed,
                         available=available, missing=missing, exclude_place_ids=sorted(pool[slot]),
                         unusable_place_ids=dict(sorted(unusable[slot].items())), **details)

    gaps = []
    for slot, count in demand.items():
        needed = 1 if slot[0] == Group.ACCOMMODATION else count
        found, known = len(pool[slot]), len(priced[slot])
        if found < needed:
            gaps.append(gap("MISSING_CANDIDATES", slot, needed, found, needed - found))
        elif known < needed:
            gaps.append(gap("MISSING_PRICES", slot, needed, known, needed - known))

    target = guidance.target_group_vnd
    if not target or not target.min or not context.party_size:
        return gaps
    budgets = defaultdict(int)
    for ref in references:
        budgets[ref.group, VISIT if ref.group == Group.SIGHTSEEING else ref.role] += (
            (ref.reference_budget or 0) * ref.count)
    party, nightly = context.party_size, {slot: slot[0] == Group.ACCOMMODATION for slot in demand}
    spend, best = {}, {}
    for slot, count in demand.items():
        best[slot] = _top_total(priced[slot], 1 if nightly[slot] else count)
        spend[slot] = sum(best[slot]) * (count if nightly[slot] else 1) * party
    shortfall = target.min - sum(spend.values())
    room = {slot: max(0, budgets[slot] * party - spend[slot]) for slot in demand}
    if shortfall <= 0 or not sum(room.values()):
        return gaps
    for slot, count in demand.items():
        share = shortfall * room[slot] / sum(room.values())
        if share < 1:
            continue
        lower = ceil((spend[slot] + share) / (count * party))
        upper = max(lower, ceil(budgets[slot] / count))
        cheap = sum(amount < lower for amount in best[slot])
        needed = 1 if nightly[slot] else count
        # The share can exceed every price in the area. Any venue dearer than the usual one still helps.
        lower = min(lower, typical_price([amount for amount, _ in priced[slot]]) + 1) if priced[slot] else lower
        gaps.append(gap("BELOW_SPENDING_TARGET", slot, needed, needed - min(needed, max(1, cheap)),
                        min(needed, max(1, cheap)), shortfall_group_vnd=round(share),
                        price_per_person_vnd=CostRange(min=lower, max=upper)))
    return gaps
