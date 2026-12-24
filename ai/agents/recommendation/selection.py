"""Normalize demand and distribute integer quotas."""
from collections import Counter
from math import ceil, floor

from shared.contracts import clock_minutes
from shared.taxonomy import matches_interest, place_services
from ai.planning.scheduling_policy import day_bounds
from .availability import opening_intervals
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


def reserve_required_meals(scored, days, reserved, limit):
    """Protect a provider for each required meal window before ranking optional venues."""
    from ai.planning.constraints import map_only

    dining = sorted((p for p in scored if p.category in DINING and not map_only(p)), key=original_key)
    for day in days:
        required = [meal for meal in day.meal_windows if meal.required]
        if not required:
            continue
        first, last = day_bounds(day)
        weekday = day.date.isoweekday() if day.date else None
        for meal in required:
            start, end = max(first, clock_minutes(meal.start)), min(last, clock_minutes(meal.end))
            providers = []
            for place in dining:
                if not supports_meal(place, meal.type):
                    continue
                duration = max(meal.duration_minutes, place.visit_duration.typical_minutes)
                intervals = opening_intervals(place.opening_hours, weekday, start, end,
                                              local_date=day.date, always_open=place.always_open)
                if any(close - open_ >= duration for open_, close in intervals):
                    providers.append(place.place_id)
            if providers and not reserved.intersection(providers) and len(reserved) < limit:
                reserved.add(providers[0])


def supports_meal(place, role):
    if place.supported_meals is not None:
        return role in place.supported_meals
    return place.data_quality.source != "places_db"


def coverage_keys(place, days):
    from ai.planning.constraints import map_only

    if map_only(place):
        return set()
    dining = place.category in DINING
    latitude, longitude = place.location.latitude, place.location.longitude
    area = (floor(latitude / .04), floor(longitude / .04))
    tags = (*place.taxonomy_tags, *place_services(place))
    keys = set()
    duration = place.visit_duration.typical_minutes
    for day in days:
        start, end = day_bounds(day)
        windows = opening_intervals(place.opening_hours, day.date.isoweekday() if day.date else None,
                                    start, end, local_date=day.date, always_open=place.always_open)
        if dining:
            for meal in day.meal_windows:
                left, right = clock_minutes(meal.start), clock_minutes(meal.end)
                if supports_meal(place, meal.type) and any(
                        min(b, right) - max(a, left) >= max(duration, meal.duration_minutes) for a, b in windows):
                    keys.add((0 if meal.required else 2, day.day, "meal", meal.type))
        elif any(b - a >= duration for a, b in windows):
            keys.add((1, day.day, "visit"))
            keys.add((3, day.day, "area", area))
            for index, (left, right) in enumerate(((0, 720), (720, 1080), (1080, 1440))):
                if any(min(b, right) - max(a, left) >= duration for a, b in windows):
                    keys.add((2, day.day, "session", index))
        if any(key[1] == day.day for key in keys):
            for index, pref in enumerate(day.preferences):
                if matches_interest(tags, (*pref.taxonomy_ids, *pref.service_tags)):
                    keys.add((0 if pref.is_hard else 2, day.day, "interest", index))
    return keys


def retain_coverage(ordered, selected, reserved, favorites, days):
    """Swap within a quota only when the replacement improves documented coverage."""
    keys = {p.place_id: coverage_keys(p, days) for p in ordered}
    counts = Counter(key for p in selected for key in keys[p.place_id])
    active = {p.place_id for p in selected}
    for candidate in ordered:
        additions = keys[candidate.place_id]
        if candidate.place_id in active or all(counts[key] >= (2 if key[2] == "meal" else 1) for key in additions):
            continue
        gains = [key for key in additions if not counts[key]]
        for index in sorted(range(len(selected)), key=lambda i: original_key(selected[i]), reverse=True):
            donor = selected[index]
            if donor.category != candidate.category or donor.place_id in reserved:
                continue
            losses = [key for key in keys[donor.place_id] - additions if counts[key] == 1]
            # Preserve every currently covered hard meal and hard day interest.
            # Visit-day coverage outranks optional sessions and geographic spread.
            if any(key[0] == 0 for key in losses):
                continue
            balance = Counter(key[0] for key in gains)
            balance.subtract(key[0] for key in losses)
            if donor.place_id in favorites and candidate.place_id not in favorites and (balance[0], balance[1]) <= (0, 0):
                continue
            meal_backups = sum(key[2] == "meal" and counts[key] == 1 for key in additions - keys[donor.place_id])
            meal_backups -= sum(key[2] == "meal" and counts[key] == 2 for key in keys[donor.place_id] - additions)
            if (*[balance[i] for i in range(4)], meal_backups) > (0, 0, 0, 0, 0):
                active.remove(donor.place_id)
                active.add(candidate.place_id)
                counts.subtract(keys[donor.place_id])
                counts.update(additions)
                selected[index] = candidate
                break
    return selected


def select(scored, groups, quotas, limit, *, required_interests=(), reserved_ids=(),
           favorite_ids=(), favorite_bonus=0., days=()):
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
    result = mandatory + optional
    if days:
        result = retain_coverage(ordered, result, {p.place_id for p in mandatory}, set(favorite_ids), days)
    result.sort(key=original_key)
    return result, adjusted
