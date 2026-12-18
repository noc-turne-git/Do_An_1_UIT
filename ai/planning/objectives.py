"""Planning utility as exact rational coefficients, scaled to integers once."""
from collections import defaultdict
from fractions import Fraction
from math import lcm

from ai.planning.constraints import (
    MEALS, MISSED_MEAL_WEIGHT, REPEATED_RESTAURANT_WEIGHT,
    budget_limit, budget_target_twice, unlimited_cost_reference,
)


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
    score_den = 100*sum(d.target_activity_count.max.value for d in p.time_constraints.days)
    window_den = sum(b-a for a, b in built.windows)
    limit = budget_limit(p.budget)
    cost_den = unlimited_cost_reference(p) if p.budget.amount is None else p.budget.amount
    target_twice = budget_target_twice(p)
    cost = built.cost_midpoint_twice
    if target_twice is not None:
        cost = m.new_int_var(0, max(target_twice, 2*built.cost_upper_bound), "budget_target_deviation")
        m.add_abs_equality(cost, built.cost_midpoint_twice-target_twice)
    components = {
        "S_places": [(clipped(m, built.score, score_den, "S_places_numerator"), score_den)],
        "T_travel": [(clipped(m, built.travel, window_den, "T_travel_numerator"), window_den)],
        "C_total": [(cost, 2*cost_den)],
        "P_soft": [],
    }
    for index, day in enumerate(p.time_constraints.days):
        counts = day.target_activity_count
        if p.target_activities_per_day is not None:
            target = p.target_activities_per_day
            deviation = m.new_int_var(0, len(built.nodes[index])+target, f"count_deviation[{day.day}]")
            m.add_abs_equality(deviation, built.day_visit_counts[index]-target)
            width = counts.max.value-counts.min.value
            components["P_soft"].append((clipped(m, deviation, width, f"P_count_numerator[{day.day}]"), width))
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
        m.add_max_equality(missing, [0, rest.value-built.day_waiting[index]])
        components["P_soft"].append((missing, 0 if rest.is_hard else rest.value))
        soft = [v for pref, v in built.preference_misses[index] if not pref.is_hard]
        components["P_soft"].append((sum(soft), len(soft)))
    if p.budget.amount is not None and limit > p.budget.amount:
        excess = m.new_int_var(0, limit-p.budget.amount, "budget_excess")
        m.add_max_equality(excess, [0, built.cost_max-p.budget.amount])
        components["P_soft"].append((excess*len(built.nodes), limit-p.budget.amount))
    components["P_soft"] = [(expr, denominator*5*len(built.nodes)) for expr, denominator in components["P_soft"]]
    weights = {"S_places": w.alpha, "T_travel": -w.beta, "C_total": -w.gamma, "P_soft": -w.delta}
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
    tie_bound = 1+sum(len(nodes)*1439 for nodes in built.nodes)
    m.maximize(utility_integer*tie_bound-sum(n.start for nodes in built.nodes for n in nodes))
    built.objective_components = components
    built.utility = utility_integer
    built.utility_scale = scale
    formula = "alpha*S_places - beta*T_travel - gamma*C_total - delta*P_soft"
    if p.optimization.prefer_meals:
        formula += f" - {MISSED_MEAL_WEIGHT}*M_missing - {REPEATED_RESTAURANT_WEIGHT}*M_repeat"
    built.objective_info = dict(formula=formula,
        integer_utility_scale=scale, weights=w.model_dump(), score_denominator=score_den,
        travel_denominator_minutes=window_den, cost_denominator=cost_den, cost_basis="midpoint", hard_cost_basis="max",
        cost_denominator_source="input_cost_reference" if p.budget.amount is None else "user_budget_amount",
        target_activities_per_day=p.target_activities_per_day,
        count_penalty_denominators=[day.target_activity_count.max.value-day.target_activity_count.min.value for day in p.time_constraints.days],
        soft_penalty_mean_denominator=5*len(built.nodes),
        budget_limit=limit, rounding="None: rational coefficients are multiplied by their least common denominator",
        soft_penalties=["activity count", "soft day window", "soft rest deficit", "budget overrun", "soft preference mismatch"],
        tie_break="Among exactly equal utility, minimize sum of activity start minutes", tie_multiplier=tie_bound,
        score_budget="Not used, as specified by section 7.3",
        unlimited_budget="Cost denominator is a safe input-derived envelope; no hard budget is invented")
    if target_twice is not None:
        built.objective_info.update(cost_basis="absolute midpoint deviation from target", budget_target_vnd=target_twice//2)
