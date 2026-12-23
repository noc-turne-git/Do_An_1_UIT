"""Normalize demand and distribute integer quotas."""
from collections import Counter
from math import ceil, floor

from shared.contracts import clock_minutes
from shared.taxonomy import matches_interest
from .contracts import DINING, Taxonomy

ORDER = {tag: index for index, tag in enumerate(Taxonomy)}
ORIGINS = {"diversity": 0, "default": 1, "inferred": 2, "explicit": 3}


def daily_demand(day):
    start = clock_minutes(day.activity_window.start.value)
    end = clock_minutes(day.activity_window.end.value)
    sessions = max(1, sum(max(start, a) < min(end, b)
                          for a, b in ((0, 720), (720, 1080), (1080, 1440))))
    return {"weekday": day.date.isoweekday() if day.date else None, "sessions": sessions, "dining": sessions + 2,
            "sightseeing": {1: 3, 2: 5, 3: 7}[sessions], "daily_target": {1: 8, 2: 11, 3: 15}[sessions]}


def demand(days, alpha, single_day_alpha=1.):
    normalized = [daily_demand(day) for day in days]
    dining = sum(day["dining"] for day in normalized)
    others = sum(day["daily_target"] for day in normalized) - dining
    return dining, ceil((single_day_alpha if len(days) == 1 else alpha) * others)


def priority_order(group):
    return -group.priority, ORDER[group.taxonomy]


def group_caps(dining, others, min_avg_per_group):
    return (min(4, max(1, dining // min_avg_per_group), dining // 2),
            min(6, max(2, others // min_avg_per_group), others // 2))


def retention_order(group):
    return -ORIGINS[group.origin], *priority_order(group)


def allocate(groups, total):
    if not groups:
        if total:
            raise ValueError("A nonzero quota requires at least one group")
        return {}
    retained = sorted(groups, key=retention_order)
    retained = retained[:max(1, total // 2)] if total else []
    if not retained:
        return {group.taxonomy: 0 for group in groups}
    minimum = min(2, total // len(retained))
    remaining = total - minimum * len(retained)
    weight = sum(group.priority for group in retained)
    shares = {g.taxonomy: remaining * (g.priority / weight if weight else 1 / len(retained))
              for g in retained}
    quotas = {g.taxonomy: 0 for g in groups}
    for g in retained:
        quotas[g.taxonomy] = minimum + floor(shares[g.taxonomy])
    ranked = sorted(retained, key=lambda g: (-(shares[g.taxonomy] % 1), *priority_order(g)))
    for g in ranked[:total - sum(quotas.values())]:
        quotas[g.taxonomy] += 1
    return quotas


def allocate_demand(groups, dining, others):
    return {**allocate([g for g in groups if g.taxonomy in DINING], dining),
            **allocate([g for g in groups if g.taxonomy not in DINING], others)}


def original_key(place):
    return -place.recommendation.score.place_score, place.place_id


def selection_key(place, *, favorite_ids, favorite_bonus, reserved_ids):
    score, identifier = original_key(place)
    if identifier in favorite_ids and identifier not in reserved_ids and place.source.type != "user_requested":
        score -= favorite_bonus
    return score, identifier


def select(scored, groups, quotas, limit, *, required_interests=(), reserved_ids=(),
           favorite_ids=(), favorite_bonus=0.):
    ordered = sorted(scored, key=original_key)
    mandatory = [p for p in ordered if p.source.type == "user_requested" or p.place_id in reserved_ids]
    selected = mandatory.copy()
    adjusted = quotas.copy()
    for dining in (True, False):
        pool = [p for p in ordered if p.source.type != "user_requested" and
                (Taxonomy(p.category) in DINING) == dining]
        keys = [g.taxonomy for g in sorted(groups, key=priority_order)
                if (g.taxonomy in DINING) == dining and quotas[g.taxonomy]]
        chosen = []
        remaining = {}
        deficits = {}
        for key in keys:
            candidates = [p for p in pool if p.category == key]
            if dining:
                # Spend the existing quota on venues with documented meal service first.
                def service_priority(place):
                    roles = getattr(place, "supported_meals", None)
                    return (not roles, "breakfast" not in (roles or ()))

                candidates.sort(key=service_priority)
            chosen.extend(candidates[:quotas[key]])
            remaining[key] = candidates[quotas[key]:]
            deficits[key] = max(0, quotas[key] - len(candidates))
        shortage = sum(deficits.values())
        initial_shortage = shortage
        for key in keys:
            extra = remaining[key][:shortage]
            chosen.extend(extra)
            adjusted[key] += len(extra)
            shortage -= len(extra)
        moved = initial_shortage - shortage
        for key in reversed(keys):
            shift = min(moved, deficits[key])
            adjusted[key] -= shift
            moved -= shift
        selected.extend(chosen)
    optional = sorted((p for p in selected[len(mandatory):] if p.place_id not in reserved_ids),
                      key=original_key)
    for tags in required_interests:
        if len(mandatory) >= limit or any(matches_interest(p.taxonomy_tags, tags) for p in mandatory):
            continue
        match = next((p for p in ordered if matches_interest(p.taxonomy_tags, tags)), None)
        if match is not None:
            mandatory.append(match)
            optional = [p for p in optional if p.place_id != match.place_id]
    optional = optional[:max(0, limit - len(mandatory))]
    if favorite_ids and favorite_bonus:
        slots = Counter(p.category for p in optional)
        required_ids = {p.place_id for p in mandatory}
        ranked = sorted((p for p in ordered if p.category in slots and p.place_id not in required_ids),
                        key=lambda p: selection_key(p, favorite_ids=favorite_ids, favorite_bonus=favorite_bonus,
                                                    reserved_ids=required_ids))
        optional = []
        for place in ranked:
            if slots[place.category]:
                optional.append(place)
                slots[place.category] -= 1
    result = sorted(mandatory + optional, key=original_key)
    return result, adjusted
