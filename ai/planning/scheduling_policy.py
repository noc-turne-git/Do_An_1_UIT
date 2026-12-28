"""Approved scheduling policy and input projections, independent of solver state."""
from collections import Counter
from dataclasses import dataclass
from statistics import median_low

from shared.contracts import SCHEDULING_PACE_ALIASES, clock_minutes
from shared.transport import TransportMode, transport_mode

# target visits, preferred maximum, daily busy minutes, rest minutes
PACE_PROFILES = {'relaxed': (3, 4, 360, 90), 'balanced': (4, 5, 480, 60), 'active': (5, 7, 600, 45)}
# Existing owner-approved default values are schema identifiers too. Lookup never rewrites the stored value.
PACE_PROFILES.update({alias: PACE_PROFILES[pace] for alias, pace in SCHEDULING_PACE_ALIASES.items()})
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
# Only typed experiences escalate. Taxonomy fallbacks keep the linear penalty.
DAILY_REPEAT_STEP = 75
PREFERRED_DAILY_REPEAT_PENALTY = 150
COMPACT_GAP_MINUTES = 75
CULTURAL_INTEREST_PENALTY = 55
DISH_REPEAT_WEIGHT = .65
WITHIN_ALLOWANCE_WEIGHT = .50
RELATED_DISH_WEIGHT = .25
EVENING_BONUS = 60
TIME_SCALE = 480
REST_ORIGINS = {'check_in', 'hotel_breakfast', 'visit'}
DEFAULT_CHECK_IN_MINUTE = 14 * 60
CHECK_IN_REST_MAX = 60
CHECK_IN_REST_WEIGHT = 2
GAP_ALLOWANCE = {'relaxed': 60, 'balanced': 30, 'active': 20}
CHECK_IN_REST = {'relaxed': 60, 'balanced': 45, 'active': 30}
# Inputs persisted before the planner wrote explicit visit preferences still
# use their original pace policy when replayed directly through the solver.
LEGACY_VISIT_PREFERENCES = {'relaxed': (2, 3), 'balanced': (3, 4), 'active': (4, 6)}


@dataclass(frozen=True)
class RoadPolicy:
    """Soft road costs. Distances beyond a soft bound stay available at a price."""
    daily_soft_meters: int
    leg_soft_meters: int
    distance_weight_per_km: int
    daily_excess_weight_per_km: int
    leg_excess_weight_per_km: int


# The soft bounds cover about 36 minutes a day and 14 minutes a leg at the
# offline speed of each mode (see routing_matrix.ROUTING_PROFILES).
ROAD_POLICIES = {
    TransportMode.CAR: RoadPolicy(15_000, 6_000, 16, 60, 40),
    TransportMode.MOTORBIKE: RoadPolicy(18_000, 7_200, 8, 30, 20),
}


def road_policy(mode):
    return ROAD_POLICIES.get(transport_mode(mode))


def type_day_allowance(days):
    """One experience type per three trip days, rounded up."""
    return max(1, (days + 2)//3)


def preferred_categories(p):
    """A repeated category is preferred only when the trip explicitly targets it."""
    from shared.experience_types import requested_types
    from shared.taxonomy import planning_interest
    targets = set()
    for day in p.time_constraints.days:
        for pref in day.preferences:
            tags = planning_interest(pref, p.interest_types)
            targets.update(tags)
            targets.update(requested_types(tags, pref.value))
    return targets


@dataclass(frozen=True)
class RepeatRule:
    """Soft variety limits for one visit category. Repeats beyond them stay available at a price."""
    days_allowed: int
    daily_allowed: int = 1
    daily_penalty: int = REPEAT_PENALTY
    daily_step: int = 0
    preferred: bool = False

    def daily_cost(self, uses):
        extra = max(0, uses - self.daily_allowed)
        return self.daily_penalty * extra + self.daily_step * extra * (extra - 1)

    def trip_cost(self, days):
        extra = max(0, days - self.days_allowed)
        if self.preferred:
            return PREFERRED_REPEAT_PENALTY * extra
        return CROSS_DAY_REPEAT_PENALTY * extra + EXTRA_REPEAT_STEP * extra * (extra - 1)


def repeat_rules(p):
    """Return the variety rule of every visit category in the solver input.

    Allowances grow when the destination mostly offers one type, or when the pool
    has fewer types than a day has visits, so scarce supply never costs a visit.
    """
    from ai.planning.constraints import is_restaurant

    supply, typed = Counter(), set()
    for place in p.candidate_places:
        category = visit_category(place)
        # Every category gets a rule. Only eligible visits count as supply.
        supply[category] += not (is_restaurant(place) or place.place_id in p.avoid_place_ids)
        if place.experience_type and category == place.experience_type:
            typed.add(category)
    days, total = len(p.time_constraints.days), sum(supply.values())
    target = max((visit_preferences(day, p.target_activities_per_day)[0] or 1 for day in p.time_constraints.days), default=1)
    daily = max(1, -(-target // max(1, sum(count > 0 for count in supply.values()))))
    allowed, preferred, rules = type_day_allowance(days), preferred_categories(p), {}
    for category, count in supply.items():
        if category is None:
            continue
        wanted = category in preferred
        if category not in typed:
            rules[category] = RepeatRule(allowed, preferred=wanted, daily_penalty=(
                SHOPPING_REPEAT_PENALTY if category == 'shopping_market' else REPEAT_PENALTY))
            continue
        share = (2 * days * count + total) // (2 * total) if total else 0
        rules[category] = RepeatRule(
            max(allowed, share), daily, PREFERRED_DAILY_REPEAT_PENALTY if wanted else REPEAT_PENALTY,
            0 if wanted else DAILY_REPEAT_STEP, wanted)
    return rules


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
    pace = SCHEDULING_PACE_ALIASES.get(day.pace.value, day.pace.value)
    return GAP_ALLOWANCE.get(pace, 30)


def check_in_rest_target(day):
    pace = SCHEDULING_PACE_ALIASES.get(day.pace.value, day.pace.value)
    return min(day.rest_minutes.value, CHECK_IN_REST.get(pace, 45))


def full_day(left, right):
    return left <= 600 and right >= 960


def visit_category(place):
    from shared.taxonomy import place_services
    # Markets and malls stay one shopping category for the existing daily limit.
    if place.experience_type and place.primary_taxonomy != 'shopping_market':
        return place.experience_type.value
    services = place_services(place)
    return services[0] if services else place.primary_taxonomy or next(iter(place.types), None)


# Ticketed half-day parks that travellers plan a day around.
MAJOR_EXPERIENCES = {'theme_park', 'water_park', 'hot_spring', 'cable_car', 'wildlife'}
MAJOR_VISIT_MINUTES = 180
# Utility cost of a trip that can afford a major attraction and visits none.
MAJOR_ATTRACTION_WEIGHT = 3.


def major_attractions(p):
    """Major attractions the budget still covers after the cheapest hotel and median meals.

    An empty result means the trip owes none: no budget, an economical trip, a single
    day, an edit of single stops, no such venue, or not enough money left.
    """
    from ai.planning.constraints import cost_in_scope, is_restaurant, meal_score
    from shared.taxonomy import planning_interest

    days = p.time_constraints.days
    if not p.budget.amount or p.optimization.budget_profile != 'utilization' or len(days) < 2:
        return frozenset()
    if p.baseline is not None and not p.baseline.adaptable_days:
        return frozenset()
    left = p.budget.amount
    if p.hotel_candidates and cost_in_scope(p.budget, 'accommodation'):
        left -= p.hotel_nights*min(hotel.nightly_cost for hotel in p.hotel_candidates)
    if cost_in_scope(p.budget, 'food'):
        dining = [place for place in p.candidate_places if is_restaurant(place)]
        for role, slots in Counter(meal.type for day in days for meal in day.meal_windows).items():
            if prices := [place.estimated_total_cost.max for place in dining if meal_score(place, role) is not None]:
                left -= slots*median_low(prices)
    index = {key: i for i, key in enumerate(p.travel_time_matrix.locations)}
    times = p.travel_time_matrix.values
    # A soft interest is priced by P_fit. Only a hard one rules an attraction out for that day.
    interests = [[tags for pref in day.preferences if pref.is_hard
                  and (tags := planning_interest(pref, p.interest_types))] for day in days]

    def reachable(place):
        return any(value is not None for j, value in enumerate(times[index[place.place_id]])
                   if j != index[place.place_id])

    return frozenset(
        place.place_id for place in p.candidate_places
        if place.experience_type and place.experience_type.value in MAJOR_EXPERIENCES
        and place.visit_duration_typical >= MAJOR_VISIT_MINUTES
        and not is_restaurant(place) and place.place_id not in p.avoid_place_ids
        and 0 < place.estimated_total_cost.max <= left and reachable(place)
        and any(visit_fits_day(place, day) and not visit_mismatch(place, wanted)
                for day, wanted in zip(days, interests)))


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
    pace = SCHEDULING_PACE_ALIASES.get(day.pace.value, day.pace.value)
    profile = PACE_PROFILES.get(pace)
    legacy = LEGACY_VISIT_PREFERENCES.get(pace)
    target = global_target if global_target is not None else day.visit_target
    if target is None and legacy:
        target = legacy[0]
    maximum = day.preferred_visit_max if day.preferred_visit_max is not None else (legacy[1] if legacy else None)
    busy = day.preferred_busy_minutes if day.preferred_busy_minutes is not None else (profile[2] if profile else None)
    return target, maximum, busy


def eligible_visit_count(p):
    from ai.planning.constraints import is_restaurant

    indexes = {key: i for i, key in enumerate(p.travel_time_matrix.locations)}
    avoided = set(p.avoid_place_ids)
    days = p.time_constraints.days
    count = 0
    for place in p.candidate_places:
        if is_restaurant(place) or place.place_id in avoided:
            continue
        index = indexes[place.place_id]
        if p.travel_time_matrix.values[index][index] is None:
            continue
        if any(visit_fits_day(place, day) for day in days):
            count += 1
    return count


def visit_fits_day(place, day):
    from ai.planning.constraints import opening_windows

    start, end = day_bounds(day)
    return any(min(close, end) - max(open_, start) >= place.visit_duration_typical
               for open_, close in opening_windows(place.opening_hours, day.date, always_open=place.always_open))


def visit_gap_rule(visits, target, fullest):
    """Name the visit shortage of a full day, or None. The objective charges the same shortfalls."""
    if not target:
        return None
    if visits == 0:
        return "empty_day"
    if visits < target and fullest - visits >= 2:
        return "day_balance"
    return "visit_shortage" if visits < target - 1 else None


def visit_shortfall_weight(p, visit_supply):
    # When the trip has enough distinct venues, avoid "saving" road distance
    # simply by dropping planned visits. Short days are handled separately.
    demand = sum(visit_preferences(day)[0] or 0 for day in p.time_constraints.days)
    return 3 if visit_supply >= demand else 1


def score_denominators(p, visit_supply):
    return (100 * max(1, visit_supply),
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
        hotel = hotels[node.place_id]
        duration = node.duration if hasattr(node, 'duration') else clock_minutes(node.departure_time)-clock_minutes(node.start_time)
        available_start, available_end = day_bounds(day)
        earliest = max(available_start, clock_minutes(hotel.check_in))
        latest = min(available_end, clock_minutes(hotel.check_in_until) if hotel.check_in_until else available_end) - duration
        if latest >= earliest:
            preferred = min(latest, max(earliest, DEFAULT_CHECK_IN_MINUTE))
            return preferred, preferred
    if node.kind == 'check_out':
        duration = node.duration if hasattr(node, 'duration') else clock_minutes(node.departure_time)-clock_minutes(node.start_time)
        return 540, max(540, min(690, clock_minutes(hotels[node.place_id].check_out) - duration))
    return None
