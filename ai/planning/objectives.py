"""Planning utility as exact rational coefficients, scaled to integers once."""
from collections import defaultdict
from fractions import Fraction
from math import lcm

from ai.planning.constraints import (
    MEALS, MISSED_MEAL_WEIGHT, REPEATED_RESTAURANT_WEIGHT,
    budget_limit, budget_target_twice, unlimited_cost_reference,
)
from ai.planning.scheduling_policy import (
    EVENING_BONUS, EXCESS_GAP_WEIGHT, IDLE_WEIGHT, REPEAT_PENALTY, TIME_SCALE, TIME_SLOTS,
    evening_opportunity, full_day, gap_allowance, preferred_node_window,
    score_denominators, visit_category, visit_mismatch, visit_preferences,
)
from shared.taxonomy import planning_interest


def clipped(model, expression, maximum, name):
    if maximum <= 0:
        return model.new_constant(0)
    result = model.new_int_var(0, maximum, name)
    model.add_min_equality(result, [expression, maximum])
    return result


def add_objective(built):
    m, p = built.model, built.input
    w = p.weights
    if not w.normalized or any(v < 0 for v in (w.alpha, w.beta, w.gamma, w.delta)):
        raise ValueError("This engine requires normalized=True and nonnegative weights")
    visit_den, meal_score_den, hotel_den = score_denominators(p)
    visit_score = sum(n.score*n.present for nodes in built.nodes for n in nodes if n.kind == 'visit')
    meal_score_total = sum(n.score*n.present for nodes in built.nodes for n in nodes if n.meal)
    hotel_score = sum(n.score*n.present for nodes in built.nodes for n in nodes if n.kind == 'check_in')
    window_den = sum(b-a for a, b in built.windows)
    limit = budget_limit(p.budget)
    cost_den = unlimited_cost_reference(p) if p.budget.amount is None else p.budget.amount
    target_twice = budget_target_twice(p)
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
        "W_idle": [(sum(built.day_waiting)-sum(built.day_rest), window_den)],
    }
    for index, day in enumerate(p.time_constraints.days):
        counts = day.target_activity_count
        if p.target_activities_per_day is not None:
            target = p.target_activities_per_day
            deviation = m.new_int_var(0, len(built.nodes[index])+target, f"count_deviation[{day.day}]")
            m.add_abs_equality(deviation, built.day_visit_counts[index]-target)
            width = counts.max.value-counts.min.value
            components["P_soft"].append((clipped(m, deviation, width, f"P_count_numerator[{day.day}]"), width))
        target, maximum, busy_budget = visit_preferences(day, p.target_activities_per_day)
        if target is not None and p.target_activities_per_day is None:
            excess = m.new_int_var(0, len(built.nodes[index]), f'pace_excess[{day.day}]')
            m.add_max_equality(excess, [0, built.day_visit_counts[index]-target])
            components['P_pace'].append((excess, max(1, target)*len(built.nodes)))
        if maximum is not None:
            excess = m.new_int_var(0, len(built.nodes[index]), f'pace_max_excess[{day.day}]')
            m.add_max_equality(excess, [0, built.day_visit_counts[index]-maximum])
            components['P_pace'].append((excess*2, max(1, maximum)*len(built.nodes)))
        if busy_budget:
            busy_excess = m.new_int_var(0, 1440, f'busy_excess[{day.day}]')
            m.add_max_equality(busy_excess, [0, built.day_busy[index]-busy_budget])
            components['P_pace'].append((busy_excess, busy_budget*len(built.nodes)))
        hotels = {h.place_id: h for h in p.hotel_candidates}
        places = {place.place_id: place for place in p.candidate_places}
        interests = [tags for pref in day.preferences if (tags := planning_interest(pref, p.interest_types))]
        categories = defaultdict(list)
        morning_visits, gaps = [], []
        for node in built.nodes[index]:
            # Only charge interior gaps. A long gap matters even when the same
            # total idle minutes could be spread over several short buffers.
            gaps.append(node.start-node.earliest_arrival-node.rest-gap_allowance(day))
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
        longest = m.new_int_var(0, 1440, f'longest_excess[{day.day}]')
        m.add_max_equality(longest, [0, *gaps])
        components['W_idle'].append((EXCESS_GAP_WEIGHT*longest, window_den))
        if morning_visits and full_day(*built.windows[index]):
            # Prefer distributing existing visits. Leave sparse days flexible.
            multiple = m.new_bool_var(f'multiple_visits[{day.day}]')
            m.add(built.day_visit_counts[index] >= 3).only_enforce_if(multiple)
            m.add(built.day_visit_counts[index] < 3).only_enforce_if(multiple.Not())
            missed = m.new_bool_var(f'empty_morning[{day.day}]')
            m.add_max_equality(missed, [0, multiple-sum(morning_visits)])
            components['P_pace'].append((missed, 8*len(built.nodes)))
        for category, choices in categories.items():
            if len(choices) > 1:
                repeats = m.new_int_var(0, len(choices), f'repeat[{category},{day.day}]')
                m.add_max_equality(repeats, [0, sum(choices)-1])
                components['P_fit'].append((REPEAT_PENALTY*repeats, visit_den))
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
        soft = [v for pref, v in built.preference_misses[index] if not pref.is_hard]
        components["P_soft"].append((sum(soft), len(soft)))
    if p.budget.amount is not None and limit > p.budget.amount:
        excess = m.new_int_var(0, limit-p.budget.amount, "budget_excess")
        m.add_max_equality(excess, [0, built.cost_max-p.budget.amount])
        components["P_soft"].append((excess*len(built.nodes), limit-p.budget.amount))
    components["P_soft"] = [(expr, denominator*5*len(built.nodes)) for expr, denominator in components["P_soft"]]
    weights = {"S_places": w.alpha, "T_travel": -w.beta, "C_total": -w.gamma, "P_soft": -w.delta,
               'P_pace': -w.delta, 'P_time': -w.delta, 'P_fit': -w.delta, 'W_idle': -IDLE_WEIGHT}
    if p.optimization.prefer_meals:
        scheduled_meals = []
        restaurant_uses = defaultdict(list)
        for nodes in built.nodes:
            for node in nodes:
                if node.kind in {"meal", "hotel_breakfast"}:
                    scheduled_meals.append(node.present)
                if node.kind == "meal":
                    restaurant_uses[node.place_id].append(node.present)
        repeats = []
        for place_id, uses in restaurant_uses.items():
            if len(uses) > 1:
                used = m.new_bool_var(f"restaurant_used[{place_id}]")
                m.add_max_equality(used, uses)
                repeats.append(sum(uses)-used)
        slots = sum(len(day.meal_windows) for day in p.time_constraints.days)
        meal_den = len(MEALS)*len(built.nodes)
        components["M_missing"] = [(slots-sum(scheduled_meals), meal_den)]
        components["M_repeat"] = [(sum(repeats), meal_den)]
        weights.update(M_missing=-MISSED_MEAL_WEIGHT, M_repeat=-REPEATED_RESTAURANT_WEIGHT)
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
    formula = f"alpha*S_places - beta*T_travel - gamma*C_total - delta*(P_soft+P_pace+P_time+P_fit) - {IDLE_WEIGHT}*W_idle"
    if p.optimization.prefer_meals:
        formula += f" - {MISSED_MEAL_WEIGHT}*M_missing - {REPEATED_RESTAURANT_WEIGHT}*M_repeat"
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
                        "soft preference coverage", "pace visit excess and busy load", "preferred service/time slots",
                        "unmatched visits and repeated categories", "idle minutes and longest daily gap beyond pace allowance"],
        tie_break="None; start minutes and day length are never rewarded", tie_multiplier=1,
        score_budget="Not used, as specified by section 7.3",
        unlimited_budget="Cost denominator is a safe input-derived envelope; no hard budget is invented")
    if target_twice is not None:
        built.objective_info.update(cost_basis="absolute midpoint deviation from target", budget_target_vnd=target_twice//2)
