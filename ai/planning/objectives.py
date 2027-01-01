"""Planning utility as exact rational coefficients, scaled to integers once."""
from collections import defaultdict
from fractions import Fraction
from math import lcm

from ai.planning.itinerary_edits import (
    HOTEL_CHANGE, LOST_MEAL, TIME_SHIFT_PER_MINUTE, UNMET_PREFERRED_VISIT, baseline_meals, change_weight, slot_key,
)
from ai.planning.constraints import (
    MEALS, MISSED_MEAL_WEIGHT, REPEATED_RESTAURANT_WEIGHT,
    budget_floor_twice, budget_limit, budget_target_twice, cost_group, cost_in_scope, legacy_transport_rate,
    unlimited_cost_reference,
)
from ai.planning.scheduling_policy import (
    EVENING_BONUS, EXCESS_GAP_WEIGHT, IDLE_WEIGHT, CROSS_DAY_REPEAT_PENALTY, TIME_SCALE, TIME_SLOTS,
    CHECK_IN_REST_MAX, CHECK_IN_REST_WEIGHT, check_in_rest_target, evening_opportunity, full_day, gap_allowance,
    preferred_node_window,
    score_denominators, visit_category, visit_mismatch, visit_preferences, repeat_rules, PREFERRED_REPEAT_PENALTY,
    LONG_GAP_MINUTES, LONG_GAP_WEIGHT, WITHIN_ALLOWANCE_WEIGHT, MAJOR_ATTRACTION_WEIGHT, major_attractions,
    EXTRA_REPEAT_STEP, IDLE_MINUTE_WEIGHT,
    DISH_FAMILY, RELATED_DISH_WEIGHT,
    day_bounds, eligible_visit_count, road_policy, visit_shortfall_weight,
)
from ai.planning.meal_requirements import trip_meal_limit
from shared.contracts import clock_minutes
from shared.taxonomy import planning_interest
from ai.planning.scheduling_policy import type_day_allowance, dish_allowance, meal_specialty, DISH_REPEAT_WEIGHT

EARLY_BUDGET_WEIGHT = Fraction(1, 4)
# After a budget raise, spending below the raised target outweighs small quality differences.
RAISED_BUDGET_WEIGHT = Fraction(2)
PREFERENCE_COVERAGE_WEIGHT = Fraction(9, 20)
EARLY_TRAVEL_WEIGHT = Fraction(3, 5)
BUDGET_RESOLUTION = 1_000


def clipped(model, expression, maximum, name):
    if maximum <= 0:
        return model.new_constant(0)
    result = model.new_int_var(0, maximum, name)
    model.add_min_equality(result, [expression, maximum])
    return result


def flexible_cost_inputs(built):
    p = built.input
    named = {r.place_id for r in p.meal_requirements if r.is_hard}
    fixed = named | set(p.must_visit_place_ids)
    covered = {key for members, _, _ in built.pass_purchases for key in members}
    day_costs, weights = [], []
    for day, nodes in zip(p.time_constraints.days, built.nodes):
        start, end = day_bounds(day)
        opportunities = [n for n in nodes if n.kind in {"visit", "meal"} and n.place_id not in fixed
                         and cost_in_scope(p.budget, cost_group(n.kind, n.budget_category))
                         and any(min(end, close) - max(start, open_) >= n.duration for open_, close in n.windows)]
        # A ticket already needed by a required place adds nothing to the flexible spend.
        tickets = sum(twice * buys[len(day_costs)] for members, buys, twice in built.pass_purchases
                      if not members & fixed)
        day_costs.append(tickets + sum((n.low + n.high) * n.present for n in opportunities
                                       if n.place_id not in covered))
        target, _, busy = visit_preferences(day, p.target_activities_per_day)
        target = max(target or 0, 1)
        meals = {n.meal for n in opportunities if n.meal}
        visits = sum(n.kind == "visit" for n in opportunities)
        visit_weight = min(end - start, busy or end - start) * min(visits, target) // target
        weights.append(visit_weight + sum(slot.duration_minutes for slot in day.meal_windows if slot.type in meals))
    return day_costs, weights


def add_budget_gap(built, model, floor, value=None):
    gap = model.new_int_var(0, floor, "budget_gap_twice_vnd")
    model.add_max_equality(gap, [0, floor - built.cost_midpoint_twice])
    if value is None:
        return gap, None
    incumbent_gap = max(0, floor - value(built.cost_midpoint_twice))
    model.add_hint(gap, incumbent_gap)
    return gap, incumbent_gap


def budget_search_utility(built, value=None):
    """Start trading off small utility differences and capped budget shortfall early."""
    model, p = built.model, built.input
    floor = budget_floor_twice(p)
    if p.optimization.budget_profile == "economical":
        # Preserve the preference for a cheaper equivalent service. Progress
        # toward the floor can offset part of the cost of a genuine upgrade.
        cost_coefficient = int(Fraction(str(p.weights.gamma)) * built.utility_scale / (2 * p.budget.amount))
        gap_coefficient = min(
            int(EARLY_BUDGET_WEIGHT * built.utility_scale / (2 * p.budget.amount)),
            max(0, cost_coefficient - 1),
        )
        if not gap_coefficient:
            return built.utility
        gap, _ = add_budget_gap(built, model, floor, value)
        return built.utility - gap_coefficient * gap
    # Round up in fixed fractions of the confirmed group budget. The objective
    # remains flat throughout the approximate 90% band. The exact phase and
    # diagnostics use the strictly-above threshold without this approximation.
    floor = 2 * ((9 * p.budget.amount + 9) // 10)
    gap, incumbent_gap = add_budget_gap(built, model, floor, value)
    step = max(1, 2 * p.budget.amount // BUDGET_RESOLUTION)
    buckets = (floor + step - 1) // step
    numerator = model.new_int_var(0, floor + step - 1, "budget_gap_rounded_numerator")
    model.add(numerator == gap + step - 1)
    rounded_gap = model.new_int_var(0, buckets, "budget_gap_steps")
    model.add_division_equality(rounded_gap, numerator, step)
    if incumbent_gap is not None:
        model.add_hint(numerator, incumbent_gap + step - 1)
        model.add_hint(rounded_gap, (incumbent_gap + step - 1) // step)
    coefficient = round(built.utility_scale * EARLY_BUDGET_WEIGHT * Fraction(step, 2 * p.budget.amount))
    quality = budget_quality_utility(built) if p.optimization.budget_profile == "utilization" else built.utility
    return quality - coefficient * rounded_gap


def raised_budget_utility(built, target):
    """The early search objective, less a charge for expected spending below a raised target."""
    model, amount = built.model, built.input.budget.amount
    step = max(1, 2 * amount // BUDGET_RESOLUTION)
    steps = (2 * target + step - 1) // step
    short = model.new_int_var(0, steps, "raised_budget_shortfall_steps")
    model.add(short * step >= 2 * target - built.cost_midpoint_twice)
    coefficient = round(built.utility_scale * RAISED_BUDGET_WEIGHT * Fraction(step, 2 * amount))
    return budget_search_utility(built) - coefficient * short


def budget_quality_utility(built):
    misses = [miss for day in built.preference_misses for pref, miss in day if not pref.is_hard]
    preference_coefficient = round(built.utility_scale * PREFERENCE_COVERAGE_WEIGHT / max(1, len(misses)))
    travel, travel_den = built.objective_components["T_travel"][0]
    travel_coefficient = round(built.utility_scale * EARLY_TRAVEL_WEIGHT / travel_den)
    return built.utility - preference_coefficient * sum(misses) - travel_coefficient * travel


def search_value(built, value):
    """The one measure every phase ranks schedules with, on the utility scale.

    It is the objective of the main search: quality, less a fixed price for each
    share of the budget below the spending floor.
    """
    p = built.input
    if built.flexible_cost_inputs is None or p.optimization.target_budget_percent is not None:
        return value(built.utility) / built.utility_scale
    utilization = p.optimization.budget_profile == "utilization"
    quality = budget_quality_utility(built) if utilization else built.utility
    rate = float(EARLY_BUDGET_WEIGHT)
    if p.optimization.budget_profile == "economical":
        rate = min(rate, p.weights.gamma)
    gap = max(0, budget_floor_twice(p) - value(built.cost_midpoint_twice)) / (2 * p.budget.amount)
    return value(quality) / built.utility_scale - rate * gap


def add_budget_priority(built, model, value=None):
    p = built.input
    limit = budget_limit(p.budget)
    gap, _ = add_budget_gap(built, model, budget_floor_twice(p), value)
    day_costs, weights = built.flexible_cost_inputs
    weight = sum(weights)
    if not weight or sum(bool(w) for w in weights) < 2:
        return gap
    total = sum(day_costs)
    deviations = []
    incumbent_balance = 0
    incumbent_total = value(total) if value is not None else 0
    for day, (cost, share) in enumerate(zip(day_costs, weights), 1):
        deviation = model.new_int_var(0, 2 * weight * limit, f"flexible_cost_deviation[{day}]")
        model.add_abs_equality(deviation, weight * cost - share * total)
        deviations.append(deviation)
        if value is not None:
            realized = abs(weight * value(cost) - share * incumbent_total)
            incumbent_balance += realized
            model.add_hint(deviation, realized)
    denominator = 4 * weight * p.budget.amount
    balance = sum(deviations)
    # Bound the secondary objective in basis points to keep coefficients small.
    balance_cap = 10_000 * limit // p.budget.amount
    balance_bp = model.new_int_var(0, balance_cap, "flexible_balance_basis_points")
    balance_numerator = model.new_int_var(0, 4 * weight * limit * 10_000, "flexible_balance_numerator")
    model.add(balance_numerator == 10_000 * balance)
    model.add_division_equality(balance_bp, balance_numerator, denominator)
    if value is not None:
        model.add_hint(balance_numerator, 10_000 * incumbent_balance)
        model.add_hint(balance_bp, 10_000 * incumbent_balance // denominator)
    return gap * (balance_cap + 1) + balance_bp


def budget_diagnostics(built, value):
    p = built.input
    expected_twice = value(built.cost_midpoint_twice)
    floor = budget_floor_twice(p)
    if floor is None:
        return expected_twice / 2, {}
    day_costs, weights = built.flexible_cost_inputs
    realized = [value(cost) for cost in day_costs]
    total, weight = sum(realized), sum(weights)
    denominator = 4 * weight * p.budget.amount
    imbalance = sum(abs(weight*cost - share*total) for cost, share in zip(realized, weights))
    return expected_twice / 2, {"budget_gap": max(0, floor - expected_twice) / (2 * p.budget.amount),
                                "flexible_balance": imbalance / denominator if denominator else 0.}


def budget_pool_cost_upper_bound(built):
    """Overestimate obtainable spend, ignoring route and preference restrictions."""
    p = built.input
    if legacy_transport_rate(p) is not None:
        return None, None
    limit = budget_limit(p.budget)
    lodging = 0
    visits = defaultdict(int)
    visit_daily = meals = 0
    for day, nodes in zip(p.time_constraints.days, built.nodes, strict=True):
        start, end = day_bounds(day)
        daily_visits = []
        daily_meals = defaultdict(int)
        for node in nodes:
            if (node.place_id in p.avoid_place_ids or node.high > limit
                    or not cost_in_scope(p.budget, cost_group(node.kind, node.budget_category))
                    or not any(min(end, close) - max(start, open_) >= node.duration for open_, close in node.windows)):
                continue
            if node.kind == "check_in":
                lodging = max(lodging, node.high)
            elif node.kind == "visit":
                daily_visits.append(node.high)
                visits[node.place_id] = max(visits[node.place_id], node.high)
            elif node.meal:
                daily_meals[node.meal] = max(daily_meals[node.meal], node.high)
        counts = day.target_activity_count
        cap = min(setting.value for setting in (counts.target, counts.max) if setting.is_hard) if (
            counts.target.is_hard or counts.max.is_hard) else len(daily_visits)
        visit_daily += sum(sorted(daily_visits, reverse=True)[:cap])
        meals += sum(daily_meals.values())
    for ticket in p.shared_passes:
        uses = sum(p.revisit_counts.get(key, 1) for key in ticket.place_ids if key in visits)
        fare = max((visits.pop(key, 0) for key in ticket.place_ids), default=0)
        visits[ticket.product_key] = fare * min(uses, -(-len(built.nodes) // ticket.valid_days))
    visit_cost = sum(cost * p.revisit_counts.get(place_id, 1) for place_id, cost in visits.items())
    fixed_and_meals = lodging + meals
    upper = min(limit, fixed_and_meals + visit_cost)
    return upper, min(upper, fixed_and_meals + visit_daily)


def reachable_meals(built):
    """Overestimate the meals the pool can serve when restaurants may not repeat freely."""
    p = built.input
    slots, supply, capped = defaultdict(int), defaultdict(int), {}
    for day, nodes in zip(p.time_constraints.days, built.nodes, strict=True):
        for meal in day.meal_windows:
            slots[meal.type] += 1
        for role in {node.meal for node in nodes if node.kind == "hotel_breakfast"}:
            supply[role] += 1
        for node in nodes:
            if node.kind == "meal":
                limit = trip_meal_limit(p, node.place_id)
                capped[node.meal, node.place_id] = len(built.nodes) if limit is None else limit
    for (role, _), uses in capped.items():
        supply[role] += uses
    return sum(min(count, supply[role]) for role, count in slots.items())


def change_terms(built):
    """Exact penalties for unmet visit preferences and needless changes to the accepted itinerary."""
    m, p = built.model, built.input
    terms = []

    def penalize(expression, weight):
        terms.append((expression * weight.numerator, weight.denominator))

    for requirement, matches in built.visit_matches:
        if not requirement.is_hard:
            missing = m.new_int_var(0, requirement.minimum_count, f"visit_missing[{requirement.requirement_id[:14]}]")
            m.add_max_equality(missing, [0, requirement.minimum_count - sum(matches)])
            penalize(missing, UNMET_PREFERRED_VISIT)
    baseline = p.baseline
    if baseline is None:
        return terms
    accepted = {slot_key(item): item for item in baseline.activities}
    found = set()
    meals = baseline_meals(baseline)
    for day, nodes in zip(p.time_constraints.days, built.nodes):
        adaptable = day.day in baseline.adaptable_days
        for node in nodes:
            if node.kind not in {"visit", "meal"}:
                continue
            key = day.day, node.place_id, node.kind, node.meal
            if item := accepted.get(key):
                found.add(key)
                penalize(1 - node.present, change_weight(baseline, day.day))
                if not adaptable:
                    shift = m.new_int_var(0, 1439, f"moved_minutes[{node.key},{day.day}]")
                    m.add_abs_equality(shift, node.start - clock_minutes(item.start_time) * node.present)
                    penalize(shift, TIME_SHIFT_PER_MINUTE)
            elif node.kind == "visit" and not adaptable:
                penalize(node.present + 0, change_weight(baseline, day.day))
        for meal in day.meal_windows:
            if (day.day, meal.type) in meals:
                served = sum(node.present for node in nodes if node.meal == meal.type)
                penalize(1 - served, LOST_MEAL)
    for key in accepted.keys() - found:
        penalize(m.new_constant(1) + 0, change_weight(baseline, key[0]))
    if baseline.hotel_id is not None:
        penalize(1 - built.hotel_vars.get(baseline.hotel_id, m.new_constant(0)), HOTEL_CHANGE)
    return terms


def add_objective(built):
    m, p = built.model, built.input
    w = p.weights
    if not w.normalized or any(v < 0 for v in (w.alpha, w.beta, w.gamma, w.delta)):
        raise ValueError("This engine requires normalized=True and nonnegative weights")
    visit_supply = eligible_visit_count(p)
    visit_den, meal_score_den, hotel_den = score_denominators(p, visit_supply)
    visit_score = sum(n.score*n.present for nodes in built.nodes for n in nodes if n.kind == 'visit')
    meal_score_total = sum(n.score*n.present for nodes in built.nodes for n in nodes if n.meal)
    hotel_score = sum(n.score*n.present for nodes in built.nodes for n in nodes if n.kind == 'check_in')
    window_den = sum(b-a for a, b in built.windows)
    limit = budget_limit(p.budget)
    cost_den = unlimited_cost_reference(p) if p.budget.amount is None else p.budget.amount
    target_twice = budget_target_twice(p)
    budget_floor = budget_floor_twice(p)
    cost = built.cost_midpoint_twice
    if target_twice is not None:
        cost = m.new_int_var(0, max(target_twice, 2*built.cost_upper_bound), "budget_target_deviation")
        m.add_abs_equality(cost, built.cost_midpoint_twice-target_twice)
    components = {
        "S_places": [(visit_score*3, visit_den*4), (meal_score_total, meal_score_den*5), (hotel_score, hotel_den*20)],
        "T_travel": [(clipped(m, built.travel, window_den, "T_travel_numerator"), window_den)],
        "C_total": [(cost, 2*cost_den)],
        "P_soft": [],
        "P_pace": [],
        "P_time": [],
        "P_fit": [],
        "W_idle": [(IDLE_MINUTE_WEIGHT*(sum(built.day_waiting)-sum(built.day_rest)), window_den)],
    }
    category_days = defaultdict(list)
    variety = repeat_rules(p)
    shortfall_weight = visit_shortfall_weight(p, visit_supply)
    places = {place.place_id: place for place in p.candidate_places}
    for index, day in enumerate(p.time_constraints.days):
        counts = day.target_activity_count
        if p.target_activities_per_day is not None:
            target = p.target_activities_per_day
            deviation = m.new_int_var(0, len(built.nodes[index])+target, f"count_deviation[{day.day}]")
            m.add_abs_equality(deviation, built.day_visit_counts[index]-target)
            width = counts.max.value-counts.min.value
            components["P_soft"].append((clipped(m, deviation, width, f"P_count_numerator[{day.day}]"), width))
        target, maximum, busy_budget = visit_preferences(day, p.target_activities_per_day)
        interests = [tags for pref in day.preferences if (tags := planning_interest(pref, p.interest_types))]
        if target is not None and p.target_activities_per_day is None:
            if target > 0 and full_day(*built.windows[index]) and p.optimization.prefer_meals:
                empty = m.new_bool_var(f"empty_visits[{day.day}]")
                relevant = [node.present for node in built.nodes[index] if node.kind == "visit"
                            and not visit_mismatch(places[node.place_id], interests)]
                m.add_max_equality(empty, [0, 1-sum(relevant)])
                components['P_pace'].append((empty, len(built.nodes)))
                if len(built.nodes) > 1 and target > 1 and not interests:
                    # Leave a visit of slack on full days without a preference
                    # to protect the existing trade-offs for curated days.
                    sparse = m.new_int_var(0, target-1, f'sparse_visits[{day.day}]')
                    m.add_max_equality(sparse, [0, target-1-built.day_visit_counts[index]])
                    components['P_pace'].append((sparse, target*len(built.nodes)))
            deviation = m.new_int_var(0, max(len(built.nodes[index]), target*shortfall_weight), f'pace_deviation[{day.day}]')
            difference = built.day_visit_counts[index]-target
            if full_day(*built.windows[index]) and p.optimization.prefer_meals:
                m.add_max_equality(deviation, [difference, -difference*shortfall_weight])
            else:
                m.add_max_equality(deviation, [0, difference])
            components['P_pace'].append((deviation, max(1, target)*len(built.nodes)))
        if maximum is not None:
            excess = m.new_int_var(0, len(built.nodes[index]), f'pace_max_excess[{day.day}]')
            m.add_max_equality(excess, [0, built.day_visit_counts[index]-maximum])
            components['P_pace'].append((excess*2, max(1, maximum)*len(built.nodes)))
        if busy_budget:
            busy_excess = m.new_int_var(0, 1440, f'busy_excess[{day.day}]')
            m.add_max_equality(busy_excess, [0, built.day_busy[index]-busy_budget])
            components['P_pace'].append((busy_excess, busy_budget*len(built.nodes)))
        hotels = {h.place_id: h for h in p.hotel_candidates}
        categories = defaultdict(list)
        morning_visits = []
        for node in built.nodes[index]:
            # Only charge interior gaps. A long gap matters even when the same
            # total idle minutes could be spread over several short buffers.
            idle = node.start-node.earliest_arrival-node.rest
            for threshold, weight in ((gap_allowance(day), EXCESS_GAP_WEIGHT), (LONG_GAP_MINUTES, LONG_GAP_WEIGHT)):
                gap = m.new_int_var(0, 1440, f'gap_excess[{node.key},{day.day},{threshold}]')
                m.add_max_equality(gap, [0, idle-threshold])
                components['W_idle'].append((weight*gap, window_den))
            if node.kind == 'visit':
                afternoon = m.new_bool_var(f'after_noon[{node.key},{day.day}]')
                m.add(node.start >= 720).only_enforce_if(afternoon)
                m.add(node.start < 720).only_enforce_if(afternoon.Not())
                morning_visits.append(node.present-afternoon)
            preferred = preferred_node_window(node, day, hotels, p.meal_requirements)
            if preferred:
                a, z = preferred
                early_time = m.new_int_var(0, 1440, f'preferred_early[{node.key},{day.day}]')
                late_time = m.new_int_var(0, 1440, f'preferred_late[{node.key},{day.day}]')
                m.add_max_equality(early_time, [0, a*node.present-node.start])
                m.add_max_equality(late_time, [0, node.start-z*node.present])
                components['P_time'].append((early_time+late_time, TIME_SCALE*len(built.nodes)))
            place = places.get(node.place_id)
            if node.kind == 'visit' and place:
                mismatch = visit_mismatch(place, interests)
                if mismatch:
                    components['P_fit'].append((mismatch*node.present, visit_den))
                if evening_opportunity(place, node.windows, interests):
                    evening = m.new_bool_var(f'evening[{node.key},{day.day}]')
                    m.add(node.start >= TIME_SLOTS['evening'][0]).only_enforce_if(evening)
                    m.add(node.start < TIME_SLOTS['evening'][0]).only_enforce_if(evening.Not())
                    components['P_fit'].append((-EVENING_BONUS*evening, visit_den))
            if node.kind == 'visit' and place and (category := visit_category(place)):
                categories[category].append(node.present)
            if node.kind == 'visit' and place and place.suitable_time_slots:
                matches = []
                for slot in sorted(set(place.suitable_time_slots)):
                    a, z = TIME_SLOTS[slot]
                    flag = m.new_bool_var(f'suitable_slot[{node.key},{day.day},{slot}]')
                    before = m.new_bool_var(f'before_slot[{node.key},{day.day},{slot}]')
                    after = m.new_bool_var(f'after_slot[{node.key},{day.day},{slot}]')
                    m.add(node.start < a).only_enforce_if(before)
                    m.add(node.start >= a).only_enforce_if(before.Not())
                    m.add(node.start+node.duration > z).only_enforce_if(after)
                    m.add(node.start+node.duration <= z).only_enforce_if(after.Not())
                    m.add(node.start >= a).only_enforce_if(flag)
                    m.add(node.start+node.duration <= z).only_enforce_if(flag)
                    m.add_bool_or([node.present.Not(), before, after, flag])
                    matches.append(flag)
                m.add(sum(matches) <= node.present)
                components['P_time'].append((node.present-sum(matches), len(built.nodes)))
        if morning_visits and full_day(*built.windows[index]):
            # Prefer distributing existing visits. Leave sparse days flexible.
            multiple = m.new_bool_var(f'multiple_visits[{day.day}]')
            m.add(built.day_visit_counts[index] >= 3).only_enforce_if(multiple)
            m.add(built.day_visit_counts[index] < 3).only_enforce_if(multiple.Not())
            missed = m.new_bool_var(f'empty_morning[{day.day}]')
            m.add_max_equality(missed, [0, multiple-sum(morning_visits)])
            components['P_pace'].append((missed, 8*len(built.nodes)))
        for category, choices in categories.items():
            used = m.new_bool_var(f"category_day[{category},{day.day}]")
            m.add_max_equality(used, choices)
            category_days[category].append(used)
            rule = variety[category]
            if len(choices) > rule.daily_allowed:
                most = len(choices)-rule.daily_allowed
                repeats = m.new_int_var(0, most, f'repeat[{category},{day.day}]')
                m.add_max_equality(repeats, [0, sum(choices)-rule.daily_allowed])
                penalty = rule.daily_penalty*repeats
                if rule.daily_step and most > 1:
                    squared = m.new_int_var(0, most**2, f'repeat_squared[{category},{day.day}]')
                    m.add_multiplication_equality(squared, [repeats, repeats])
                    penalty += rule.daily_step*(squared-repeats)
                components['P_fit'].append((penalty, visit_den))
        left, right = built.windows[index]
        early, late = [], []
        for node in built.nodes[index]:
            if not day.activity_window.start.is_hard:
                e = m.new_int_var(0, 1440, f"early[{node.key},{day.day}]")
                m.add_max_equality(e, [0, left*node.present-node.start])
                early.append(e)
            if not day.activity_window.end.is_hard:
                z = m.new_int_var(0, 1440, f"late[{node.key},{day.day}]")
                m.add_max_equality(z, [0, node.start+node.duration*node.present-right*node.present])
                late.append(z)
        emax = m.new_int_var(0, 1440, f"early_max[{day.day}]")
        lmax = m.new_int_var(0, 1440, f"late_max[{day.day}]")
        m.add_max_equality(emax, [0, *early])
        m.add_max_equality(lmax, [0, *late, *([built.end_times[index]-right] if not day.activity_window.end.is_hard else [])])
        components["P_soft"].append((clipped(m, emax+lmax, right-left, f"P_window_numerator[{day.day}]"), right-left))
        rest = day.rest_minutes
        missing = m.new_int_var(0, rest.value, f"rest_missing[{day.day}]")
        m.add_max_equality(missing, [0, rest.value*built.active_days[index]-built.day_rest[index]])
        components["P_soft"].append((missing, 0 if rest.is_hard else rest.value))
        if index == 0 and p.hotel_nights and (target_rest := check_in_rest_target(day)):
            deviation = m.new_int_var(0, rest.value, "check_in_rest_deviation")
            components["P_time"].append((CHECK_IN_REST_WEIGHT*deviation, TIME_SCALE*len(built.nodes)))
            m.add_max_equality(deviation, [0, target_rest-built.check_in_rest,
                                           built.check_in_rest-CHECK_IN_REST_MAX])
        soft = [v for pref, v in built.preference_misses[index] if not pref.is_hard]
        components["P_soft"].append((sum(soft), len(soft)))
    if p.budget.amount is not None and limit > p.budget.amount:
        excess = m.new_int_var(0, limit-p.budget.amount, "budget_excess")
        m.add_max_equality(excess, [0, built.cost_max-p.budget.amount])
        components["P_soft"].append((excess*len(built.nodes), limit-p.budget.amount))
    for category, days in category_days.items():
        repeated_days = m.new_int_var(0, len(days), f"category_days_repeat[{category}]")
        m.add_max_equality(repeated_days, [0, sum(days)-variety[category].days_allowed])
        if variety[category].preferred:
            components["P_fit"].append((PREFERRED_REPEAT_PENALTY*repeated_days, visit_den))
            continue
        squared = m.new_int_var(0, len(days)**2, f"category_days_squared[{category}]")
        m.add_multiplication_equality(squared, [repeated_days, repeated_days])
        components["P_fit"].append((CROSS_DAY_REPEAT_PENALTY*repeated_days
                                    + EXTRA_REPEAT_STEP*(squared-repeated_days), visit_den))
    components["P_soft"] = [(expr, denominator*5*len(built.nodes)) for expr, denominator in components["P_soft"]]
    weights = {"S_places": w.alpha, "T_travel": -w.beta, "C_total": -w.gamma, "P_soft": -w.delta,
               'P_pace': -w.delta, 'P_time': -w.delta, 'P_fit': -w.delta, 'W_idle': -IDLE_WEIGHT}
    if p.optimization.prefer_meals:
        if road := road_policy(p.travel_distance_matrix.mode):
            components["D_road"] = [(road.distance_weight_per_km*built.distance, 1000*window_den)]
            components["D_road"].append((road.leg_excess_weight_per_km*sum(built.long_legs), 1000*window_den))
            # Sum actual selected edges, including real start/end legs. A long
            # day cannot be offset by a short day elsewhere in the trip.
            longest_leg = max((distance for row in p.travel_distance_matrix.values
                               for distance in row if distance is not None), default=0)
            for index, edges in enumerate(built.edge_data):
                distance = sum(edge[1] for edge in edges.values())
                upper = (len(built.nodes[index])+1)*longest_leg
                over = m.new_int_var(0, upper, f"road_excess_m[{index}]")
                m.add_max_equality(over, [0, distance-road.daily_soft_meters])
                components["D_road"].append((road.daily_excess_weight_per_km*over, 1000*window_den))
            weights["D_road"] = -w.beta
        scheduled_meals = []
        restaurant_uses = defaultdict(list)
        dish_uses = defaultdict(list)
        dish_day_uses = defaultdict(lambda: defaultdict(list))
        for day_index, nodes in enumerate(built.nodes):
            for node in nodes:
                if node.kind in {"meal", "hotel_breakfast"}:
                    scheduled_meals.append(node.present)
                if node.kind == "meal":
                    restaurant_uses[node.place_id].append(node.present)
                    if specialty := meal_specialty(places[node.place_id]):
                        dish_uses[specialty].append(node.present)
                        dish_day_uses[specialty][day_index].append(node.present)
        repeats = []
        for place_id, uses in restaurant_uses.items():
            if len(uses) > 1:
                used = m.new_bool_var(f"restaurant_used[{place_id}]")
                m.add_max_equality(used, uses)
                repeats.append(sum(uses)-used)
        slots = sum(len(day.meal_windows) for day in p.time_constraints.days)
        if scheduled_meals:
            built.meal_priority = (slots + 1) * sum(scheduled_meals) - sum(repeats)
            built.meal_priority_upper = (slots + 1) * reachable_meals(built)
        meal_den = len(MEALS)*len(built.nodes)
        components["M_missing"] = [(slots-sum(scheduled_meals), meal_den)]
        components["M_repeat"] = [(sum(repeats), meal_den)]
        dish_repeats = []
        within_allowance = []
        family_uses = defaultdict(list)
        for dish, uses in dish_uses.items():
            excess = m.new_int_var(0, len(uses), f"dish_repeat[{dish}]")
            daily_excess = []
            for day_index, day_uses in dish_day_uses[dish].items():
                repeated = m.new_int_var(0, len(day_uses), f"dish_day_repeat[{dish},{day_index}]")
                m.add_max_equality(repeated, [0, sum(day_uses)-1])
                daily_excess.append(repeated)
            m.add_max_equality(excess, [0, sum(uses)-dish_allowance(len(built.nodes)), sum(daily_excess)])
            dish_repeats.append(excess)
            family = DISH_FAMILY.get(dish)
            if dish_allowance(len(built.nodes)) > 1 or family:
                used = m.new_bool_var(f"dish_used[{dish}]")
                m.add_max_equality(used, uses)
                if family:
                    family_uses[family].append(used)
                within_allowance.append(sum(uses)-used-excess)
        components["M_dish_repeat"] = [(sum(dish_repeats), meal_den)]
        related = []
        for family, uses in family_uses.items():
            excess = m.new_int_var(0, len(uses), f'family_repeat[{family}]')
            m.add_max_equality(excess, [0, sum(uses)-type_day_allowance(len(built.nodes))])
            related.append(excess)
        components["M_related"] = [(sum(related), meal_den)]
        weights["M_related"] = -RELATED_DISH_WEIGHT
        components["M_dish_within"] = [(sum(within_allowance), meal_den)]
        weights['M_dish_within'] = -WITHIN_ALLOWANCE_WEIGHT
        weights['M_dish_repeat'] = -DISH_REPEAT_WEIGHT
        weights.update(M_missing=-MISSED_MEAL_WEIGHT, M_repeat=-REPEATED_RESTAURANT_WEIGHT)
    if major := major_attractions(p):
        missed = m.new_bool_var("major_attraction_missed")
        m.add_max_equality(missed, [0, 1-sum(n.present for nodes in built.nodes for n in nodes
                                             if n.kind == "visit" and n.place_id in major)])
        components["P_major"] = [(missed, 1)]
        weights["P_major"] = -MAJOR_ATTRACTION_WEIGHT
    if changes := change_terms(built):
        components["P_change"] = changes
        weights["P_change"] = -1
    if target_twice is None and p.optimization.budget_profile in {"utilization", "no_target"}:
        weights["C_total"] = 0
    if budget_floor is not None:
        built.flexible_cost_inputs = flexible_cost_inputs(built)
    terms = []
    for key, weight in weights.items():
        for expr, denominator in components[key]:
            if denominator and weight:
                terms.append((expr, Fraction(str(weight))/denominator))
    scale = lcm(*(coefficient.denominator for _, coefficient in terms))
    utility_integer = sum(expr*int(coefficient*scale) for expr, coefficient in terms)
    m.maximize(utility_integer)
    built.objective_components = components
    built.utility = utility_integer
    built.utility_scale = scale
    cost_term = " - gamma*C_total" if weights["C_total"] else ""
    formula = f"alpha*S_places - beta*T_travel{cost_term} - delta*(P_soft+P_pace+P_time+P_fit) - {IDLE_WEIGHT}*W_idle"
    if "D_road" in components:
        formula += " - beta*D_road"
    if p.optimization.prefer_meals:
        formula += f" - {MISSED_MEAL_WEIGHT}*M_missing - {REPEATED_RESTAURANT_WEIGHT}*M_repeat"
        formula += f" - {DISH_REPEAT_WEIGHT}*M_dish_repeat"
        formula += f" - {WITHIN_ALLOWANCE_WEIGHT}*M_dish_within"
        formula += f" - {RELATED_DISH_WEIGHT}*M_related"
    if "P_major" in components:
        formula += f" - {MAJOR_ATTRACTION_WEIGHT}*P_major"
    if "P_change" in components:
        formula += " - P_change"
    built.objective_info = dict(formula=formula,
        integer_utility_scale=scale, weights=w.model_dump(), score_denominator=visit_den,
        score_denominators=dict(visits=visit_den, meals=meal_score_den, hotel=hotel_den),
        travel_denominator_minutes=window_den, cost_denominator=cost_den, cost_basis="midpoint", hard_cost_basis="max",
        cost_denominator_source="input_cost_reference" if p.budget.amount is None else "user_budget_amount",
        target_activities_per_day=p.target_activities_per_day,
        count_penalty_denominators=[day.target_activity_count.max.value-day.target_activity_count.min.value for day in p.time_constraints.days],
        soft_penalty_mean_denominator=5*len(built.nodes),
        budget_limit=limit, rounding="None: rational coefficients are multiplied by their least common denominator",
        soft_penalties=["explicit activity count", "soft day window", "allocated rest deficit", "budget overrun",
                        "soft preference coverage", "pace daily shortfall, excess and busy load",
                        "preferred service/time slots",
                        "unmatched visits and repeated categories", "idle minutes and each gap beyond pace allowance"],
        tie_break="None; start minutes and day length are never rewarded", tie_multiplier=1,
        score_budget="Not used, as specified by section 7.3",
        unlimited_budget="Cost denominator is a safe input-derived envelope; no hard budget is invented")
    if target_twice is not None:
        built.objective_info.update(cost_basis="absolute midpoint deviation from target", budget_target_vnd=target_twice//2)
    if budget_floor is not None:
        built.objective_info.update(budget_profile=p.optimization.budget_profile, budget_floor_vnd=budget_floor / 2,
                                    budget_objective="Quality with a midpoint gap penalty, then guarded exact gap and flexible balance")
        if p.optimization.budget_profile == "utilization" and target_twice is None:
            built.objective_info["cost_basis"] = "midpoint of source group rates where available"
