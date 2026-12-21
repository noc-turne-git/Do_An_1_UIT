"""Approved scheduling policy and input projections, independent of solver state."""
from shared.contracts import clock_minutes

# target visits, preferred maximum, daily busy minutes, rest minutes
PACE_PROFILES = {'relaxed': (2, 3, 360, 90), 'balanced': (3, 4, 480, 60), 'active': (4, 6, 600, 45)}
# Existing owner-approved default values are schema identifiers too. Lookup never rewrites the stored value.
PACE_PROFILES.update({'thư thả': PACE_PROFILES['relaxed'], 'cân bằng': PACE_PROFILES['balanced'],
                      'khám phá nhiều': PACE_PROFILES['active']})
# Prefer short buffers. Longer unscheduled gaps carry a progressive penalty.
IDLE_WEIGHT = .18
IDLE_MINUTE_WEIGHT = 2
EXCESS_GAP_WEIGHT = 3
LONG_GAP_MINUTES = 60
LONG_GAP_WEIGHT = 6
REPEAT_PENALTY = 300
SHOPPING_REPEAT_PENALTY = 540
CROSS_DAY_REPEAT_PENALTY = 240
EXTRA_REPEAT_STEP = 60
PREFERRED_REPEAT_PENALTY = 60
CAR_DISTANCE_WEIGHT_PER_KM = 16
CAR_DAILY_SOFT_METERS = 15000
CAR_EXCESS_WEIGHT_PER_KM = 60
CAR_LEG_SOFT_METERS = 6000
CAR_LEG_EXCESS_WEIGHT_PER_KM = 40
COMPACT_GAP_MINUTES = 75
CULTURAL_INTEREST_PENALTY = 55
DISH_REPEAT_WEIGHT = .65
WITHIN_ALLOWANCE_WEIGHT = .50
RELATED_DISH_WEIGHT = .25
EVENING_BONUS = 60
TIME_SCALE = 480
REST_ORIGINS = {'check_in', 'hotel_breakfast', 'visit'}


def type_day_allowance(days):
    """One experience type per three trip days, rounded up."""
    return max(1, (days + 2)//3)


def preferred_categories(p):
    """A repeated category is preferred only when the trip explicitly targets it."""
    from shared.taxonomy import planning_interest
    return {tag for day in p.time_constraints.days for pref in day.preferences
            for tag in planning_interest(pref, p.interest_types)}


def dish_allowance(days):
    """A specialty may reappear once per two trip days, rounded up."""
    return max(1, (days + 1)//2)


def meal_specialty(place):
    # A broad multi-dish menu does not establish which dish a traveller orders.
    dishes = place.dish_types or []
    return dishes[0] if len(dishes) == 1 and dishes[0] not in {'rice_meal','royal_platter'} else None


# Similar preparations, not ingredient claims. For example, bánh canh can be
# served without fish. Only use known, single-specialty catalog labels.
DISH_FAMILIES = {
    'noodle_soup': ('fish_noodle', 'banh_canh', 'jellyfish_noodle', 'mantis_shrimp_noodle',
                    'stone_crab_noodle', 'bun_bo', 'bun_rieu', 'bun_thang',
                    'chicken_pho', 'beef_pho', 'pho', 'bun_mam', 'bun_nuoc_leo', 'snail_noodle'),
    'hotpot': ('hotpot', 'beef_hotpot', 'goat_hotpot', 'chicken_hotpot', 'sturgeon_hotpot',
               'fermented_fish_hotpot', 'stingray_hotpot', 'lau_tha'),
    'hu_tieu': ('hu_tieu', 'squid_hu_tieu', 'vegetarian_hu_tieu', 'nam_vang_noodle'),
    'banh_mi': ('banh_mi', 'banh_mi_xiu_mai'),
    'porridge': ('fish_porridge', 'offal_porridge'),
}
DISH_FAMILY = {dish: family for family, dishes in DISH_FAMILIES.items() for dish in dishes}


def gap_allowance(day):
    profile = PACE_PROFILES.get(day.pace.value)
    return {2: 60, 4: 20}.get(profile[0] if profile else None, 30)


def full_day(left, right):
    return left <= 600 and right >= 960


def visit_category(place):
    from shared.taxonomy import place_services
    services = place_services(place)
    return services[0] if services else place.primary_taxonomy or next(iter(place.types), None)


TIME_SLOTS = {'morning': (0, 720), 'afternoon': (720, 1080), 'evening': (1080, 1440)}


def visit_mismatch(place, interests):
    """Partial credit for related outdoor venues never satisfies a required interest."""
    from shared.taxonomy import matches_interest, planning_place_tags
    tags = planning_place_tags(place)
    if not interests or any(matches_interest(tags, types) for types in interests):
        return 0
    outdoor = {'beach', 'nature_scenery'}
    if outdoor.intersection(tags) and any(outdoor.intersection(types) for types in interests):
        return 45
    if {'culture_history', 'temple_religious', 'museum'}.intersection(tags):
        return CULTURAL_INTEREST_PENALTY
    # Shopping is a distinct activity, especially when it extends a nature
    # itinerary into the evening. Keep the original mismatch cost for it.
    if 'shopping_market' in tags:
        return 220
    return 80


def evening_opportunity(place, windows, interests):
    """Use verified opening intervals when the catalog has no explicit slots."""
    if not interests or visit_mismatch(place, interests):
        return False
    if place.suitable_time_slots:
        return 'evening' in place.suitable_time_slots
    return bool(windows) and all(a >= 17*60 and z >= 19*60 for a, z in windows)


def day_bounds(day):
    left = clock_minutes(day.availability.start) if day.availability else 480
    right = clock_minutes(day.availability.end) if day.availability else 1320
    if day.activity_window.start.is_hard:
        left = clock_minutes(day.activity_window.start.value)
    if day.activity_window.end.is_hard:
        right = clock_minutes(day.activity_window.end.value)
    return left, right


def visit_preferences(day, global_target=None):
    profile = PACE_PROFILES.get(day.pace.value)
    target = global_target if global_target is not None else day.visit_target
    if target is None and profile:
        target = profile[0]
    maximum = day.preferred_visit_max if day.preferred_visit_max is not None else (profile[1] if profile else None)
    busy = day.preferred_busy_minutes if day.preferred_busy_minutes is not None else (profile[2] if profile else None)
    return target, maximum, busy


def visit_shortfall_weight(p):
    # When the trip has enough distinct venues, avoid "saving" road distance
    # simply by dropping planned visits. Short days are handled separately.
    from ai.planning.constraints import is_restaurant
    supply = sum(not is_restaurant(place) for place in p.candidate_places)
    demand = sum(visit_preferences(day)[0] or 0 for day in p.time_constraints.days)
    return 3 if supply >= demand else 1


def score_denominators(p):
    from ai.planning.constraints import is_restaurant

    return (100 * max(1, sum(not is_restaurant(place) for place in p.candidate_places)),
            100 * max(1, sum(len(d.meal_windows) for d in p.time_constraints.days)),
            100 if p.hotel_candidates else 0)


def preferred_node_window(node, day, hotels, requirements=()):
    if node.kind in {'meal', 'hotel_breakfast'}:
        role = node.meal if hasattr(node, 'meal') else node.meal_type
        duration = node.duration if hasattr(node, 'duration') else clock_minutes(node.departure_time)-clock_minutes(node.start_time)
        start_only = [r for r in requirements if r.applies_on(day.day) and r.role == role
                      and not r.is_hard and r.earliest_start is not None and r.latest_end is None
                      and (not r.place_reference or getattr(r, 'place_id', None) == node.place_id)]
        if start_only:
            a = clock_minutes(start_only[0].earliest_start)
            return a, a
        meal = next((m for m in day.meal_windows if m.type == role), None)
        if meal and meal.preferred_start is not None:
            a = clock_minutes(meal.preferred_start)
            z = clock_minutes(meal.preferred_end) - duration
            # A truncated preference (e.g. breakfast ending at day start)
            # cannot accommodate service, let the actual meal window govern.
            return (a, z) if z >= a else None
        if meal:
            from ai.planning.meal_requirements import MEAL_POLICY

            policy = MEAL_POLICY[meal.type]
            left, right = max(meal.start, policy.preferred_start), min(meal.end, policy.preferred_end)
            if left <= right:
                a = clock_minutes(left)
                z = clock_minutes(right) - duration
                return (a, z) if z >= a else None
    if node.kind == 'check_in':
        start = clock_minutes(hotels[node.place_id].check_in)
        return start, min(1439, start + 180)
    if node.kind == 'check_out':
        duration = node.duration if hasattr(node, 'duration') else clock_minutes(node.departure_time)-clock_minutes(node.start_time)
        return 540, max(540, min(690, clock_minutes(hotels[node.place_id].check_out) - duration))
    return None
