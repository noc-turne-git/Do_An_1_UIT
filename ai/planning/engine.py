"""Offline PlanningEngine implementation; callers own presentation and phase policy."""
import asyncio
from collections import defaultdict
from dataclasses import dataclass
import json
from math import ceil
from pathlib import Path
import threading
import time

from ortools.sat.python import cp_model

from ai.logging import log_execution
from ai.planning.extraction import extract_itinerary, snapshot
from ai.planning.constraints import budget_floor_twice, spending_floor
from ai.planning.objectives import (
    add_budget_priority, budget_diagnostics, budget_pool_cost_upper_bound, budget_quality_utility,
    budget_search_utility, clipped, search_value,
)
from ai.planning.scheduling_policy import (
    COMPACT_GAP_MINUTES, DISH_FAMILY,
    check_in_rest_target, day_bounds, full_day, major_attractions, meal_specialty, preferred_node_window, road_policy,
    visit_category, visit_preferences,
)
from ai.planning.itinerary_edits import (
    baseline_meals, fills_replacement, matches_target, replacement_groups, slot_key,
)
from ai.planning.neighborhoods import replace_poor_value, search_routes, seed_full_model, spending_ceiling
from ai.planning.preflight import meals_needing_repeats
from ai.planning.solvers.alns import supported as route_search_supported
from ai.planning.solvers.cp_sat import build_model, explain_conflict
from shared.contracts import clock_minutes
from shared.taxonomy import matches_interest, planning_interest, planning_place_tags


SOLUTION_STATUSES = (cp_model.OPTIMAL, cp_model.FEASIBLE)
MIN_DENSE_FOLLOWUP_SECONDS = 1.
MIN_RESTRICTED_FOLLOWUP_SECONDS = .4
MIN_ROUTE_SEARCH_SECONDS = 3.
# Smaller trips share the window: route search supplies the start, CP-SAT continues from it.
SEED_ROUTE_SHARE = .4
# A 25-node day trip did worse with a shared window, 74 and 82 nodes did better.
MIN_ROUTE_NODES = 50
MIN_CEILING_NODES = 20
SEED_MODEL_SECONDS = 1.5
SPENDING_CEILING_SECONDS = .15
VALUE_CEILING_SECONDS = .3
VALUE_CHECK_SECONDS = .5
MIN_VALUE_RESERVE_SECONDS = 8.  # Shorter windows only use time the other phases leave.
EDIT_SEED_SHARE = .4
CONFLICT_SECONDS = 5.
# Reasons backed by a bound. Every other shortfall reports an unfinished search.
PROVEN_BUDGET_REASONS = {
    "candidate_cost_envelope_below_target": "hard_budget",
    "daily_activity_count_envelope_below_target": "hard_budget_and_activity_limits",
    "candidate_ceiling_below_target": "all_meals_distinct_venues",
    "price_range_ceiling_below_target": "hard_budget_all_meals_distinct_venues",
    "repeat_ceiling_below_target": "hard_budget_all_meals",
    "quality_ceiling_below_target": "hard_budget_all_meals_distinct_venues_same_hotel_score_no_extra_visits",
    "below_target_under_incumbent_guardrails": "incumbent_quality_guardrails",
}


@dataclass
class SolveResult:
    itinerary: object
    native_status: str
    metrics: dict | None
    statistics: dict
    model_summary: dict
    objective: dict


class SolutionRecorder(cp_model.CpSolverSolutionCallback):
    def __init__(self, built, stream, progress):
        super().__init__()
        self.built, self.stream, self.progress = built, stream, progress
        self.count = 0
        self.offset = 0
        self.global_bound = None
        self.first_solution_seconds = None

    def on_solution_callback(self):
        self.count += 1
        if self.first_solution_seconds is None:
            self.first_solution_seconds = self.offset+self.wall_time
        if not (self.stream or self.progress):
            return
        days, metrics = snapshot(self.built, self.value)
        record = dict(solution_index=self.count, elapsed_seconds=self.offset+self.wall_time,
            objective_value=self.objective_value,
            best_bound=self.best_objective_bound if self.global_bound is None else self.global_bound,
            metrics=metrics, days=[d.model_dump(mode="json") for d in days])
        if self.stream:
            self.stream.write(json.dumps(record, ensure_ascii=False)+"\n")
            self.stream.flush()
        if self.progress:
            self.progress({"event": "solution", **record})

    def set_phase_limit(self, solver, search_started, deadline):
        now = time.monotonic()
        self.offset = now - search_started
        remaining = max(0., deadline - now)
        solver.parameters.max_time_in_seconds = remaining
        return remaining > 0


def budget_shortfall_message(diagnostic, amount):
    """State the share used and whether the shortfall is proven or an unfinished search."""
    percent = str(diagnostic["used_percent"]).replace(".", ",")
    used = f"Chi phí kỳ vọng đạt {percent}% ngân sách, chưa vượt mục tiêu 90%."
    upper = diagnostic.get("upper_percent")
    if upper is not None and upper >= 90:
        # The hard cap applies to the top of every price range.
        used += f" Nếu mọi dịch vụ ở mức giá cao nhất, chi phí đạt {str(upper).replace('.', ',')}% ngân sách."
    ceilings = [value for key in ("optimistic_pool_upper_vnd", "optimistic_count_upper_vnd", "price_ceiling_vnd",
                                  "quality_ceiling_vnd") if (value := diagnostic.get(key)) is not None]
    # Round the bound up so the stated ceiling is never tighter than the proof.
    limit = f"{ceil(1000 * min(ceilings) / amount) / 10:.1f}".replace(".", ",") if ceilings else None
    if diagnostic["reason"] == "below_target_under_incumbent_guardrails":
        return f"{used} Đã chứng minh không thể chi thêm nếu giữ nguyên chất lượng của lịch hiện có."
    if diagnostic["target_status"] == "proven_infeasible":
        scope = {
            "candidate_ceiling_below_target": "dù chọn các ứng viên đắt nhất, với đủ bữa và không lặp quán",
            "quality_ceiling_below_target": "khi giữ đủ bữa, không lặp quán, không hạ điểm khách sạn và không thêm điểm tham quan",
            "repeat_ceiling_below_target": "khi giữ đủ bữa và chi phí cận trên không vượt ngân sách",
            "price_range_ceiling_below_target": "khi giữ đủ bữa, không lặp quán và chi phí cận trên không vượt ngân sách",
        }.get(diagnostic["reason"], "với các ứng viên hiện có")
        return (f"{used} Đã chứng minh mức chi không thể vượt {limit}% {scope}. "
                "Từ mức hiện tại đến trần này, chưa tìm được phương án chi thêm mà chất lượng tốt hơn trong thời gian cho phép.")
    return f"{used} Chưa tìm được phương án chi thêm mà chất lượng tốt hơn trong thời gian cho phép. Chưa chứng minh là không thể."


def hint_solution(model, solver):
    model.clear_hints()
    assignment = solver.response_proto.solution
    size = min(len(assignment), len(model.proto.variables))
    model.proto.solution_hint.vars.extend(range(size))
    model.proto.solution_hint.values.extend(assignment if size == len(assignment) else list(assignment)[:size])


def meal_seed_objective(built, misses, budget_choices):
    priority = built.meal_priority
    if budget_choices:
        priority = (len(misses) + 1) * priority - sum(misses)
    if built.input.travel_distance_matrix.mode == "car":
        longest = max((meters for row in built.input.travel_distance_matrix.values
                       for meters in row if meters is not None), default=0)
        # The selected circuit has at most one more edge than its stops.
        distance_bound = longest * sum(len(nodes) + 1 for nodes in built.nodes)
        return (distance_bound + 1) * priority - built.distance
    return priority


def incumbent_rank(built, solver):
    value = solver.value
    return (
        value(built.meal_priority) if built.meal_priority is not None else 0,
        search_value(built, value),
        -value(built.distance),
        -value(built.travel),
    )


def restrict_meal_seed(model, built):
    """Try a smaller pool first while retaining every hard model constraint."""
    p = built.input
    must = (set(p.must_visit_place_ids) | set(p.revisit_counts)
            | {r.place_id for r in [*p.meal_requirements, *p.price_limits] if r.is_hard})
    must.update(pid for group in p.required_place_groups for pid in group.place_ids)
    must.update(major_attractions(p))
    avoid = set(p.avoid_place_ids)
    guidance = p.budget_guidance
    bands = {item.role: item.reference_per_person_vnd for item in guidance.roles
             if item.category == "food"} if guidance and guidance.profile == "utilization" else {}
    prices = p.price_snapshots
    tags = {place.place_id: planning_place_tags(place) for place in p.candidate_places}
    for day, nodes in zip(p.time_constraints.days, built.nodes):
        start, end = day_bounds(day)
        pools = defaultdict(list)
        for node in nodes:
            if node.kind in {"meal", "visit"} and node.place_id not in must and node.place_id not in avoid and any(
                    min(end, close) - max(start, open_) >= node.duration for open_, close in node.windows):
                pools[node.meal].append(node)
        for role, choices in pools.items():
            count = 5 if role else max(6, day.target_activity_count.target.value * 2)
            choices.sort(key=lambda node: (-node.score, node.high, node.place_id))
            retained = {node.key for node in choices[:count]}
            if (role is None and p.optimization.budget_profile == "utilization"
                    and p.optimization.target_budget_percent is None and built.flexible_cost_inputs is not None):
                for preference in day.preferences:
                    interest = planning_interest(preference, p.interest_types)
                    preferred = [node.key for node in choices if matches_interest(tags[node.place_id], interest)]
                    retained.update(preferred[:2])
            if band := bands.get(role):
                # Preserve the best options above and below the reference, as
                # well as inside the band. The full search retains every node.
                by_tier = {}
                for node in choices:
                    price = prices.get(node.place_id)
                    if (price is None or price.normalized_min is None
                            or (price.evidence.get("comparison_unit") or price.evidence.get("price_unit")) != "VND_PER_PERSON_MEAL"):
                        continue
                    midpoint = (price.normalized_min + price.normalized_max) / 2
                    tier = -1 if midpoint < band.min else 1 if midpoint > band.max else 0
                    by_tier.setdefault(tier, node.key)
                retained.update(by_tier.values())
            for node in choices:
                if node.key not in retained:
                    model.add(node.present == 0)


def compact_routes(model, built, places):
    """Search a restricted copy. None of these limits apply to the full model."""
    road = road_policy(built.input.travel_distance_matrix.mode)
    restaurants = defaultdict(list)
    specialties = defaultdict(list)
    for i, nodes in enumerate(built.nodes):
        day = built.input.time_constraints.days[i]
        model.add(sum(v[1] for v in built.edge_data[i].values()) <= road.daily_soft_meters)
        target = visit_preferences(day, built.input.target_activities_per_day)[0]
        if target is not None and full_day(*built.windows[i]):
            model.add(built.day_visit_counts[i] == target)
        model.add(sum(n.present for n in nodes if n.meal) == len(day.meal_windows))
        model.add_at_most_one(n.present for n in nodes if n.kind == 'visit'
                              and visit_category(places[n.place_id]) == 'shopping_market')
        dishes = defaultdict(list)
        for n in nodes:
            model.add(n.start-n.earliest_arrival-n.rest <= COMPACT_GAP_MINUTES)
            if n.kind == 'meal':
                restaurants[n.place_id].append(n.present)
                if dish := meal_specialty(places[n.place_id]):
                    dishes[DISH_FAMILY.get(dish, dish)].append(n.present)
                    specialties[dish].append(n.present)
        for choices in dishes.values():
            model.add_at_most_one(choices)
    model.add(sum(built.long_legs) == 0)
    for choices in restaurants.values():
        model.add_at_most_one(choices)
    # Menus with no unique specialty already have the one-restaurant limit.
    flexible = sum(meal_specialty(places[key]) is None for key in restaurants)
    slots = sum(len(day.meal_windows) for day in built.input.time_constraints.days)
    if len(specialties)+flexible >= slots:
        for choices in specialties.values():
            model.add_at_most_one(choices)


def guard_schedule_timing(model, built, incumbent, *, check_in_slack=0):
    value = incumbent.value
    waiting = sum(built.day_waiting) - sum(built.day_rest)
    model.add(waiting <= value(waiting))
    if not isinstance(built.check_in_rest, int):
        target_rest = check_in_rest_target(built.input.time_constraints.days[0])
        model.add(built.check_in_rest >= min(target_rest, value(built.check_in_rest)))
    hotels = {hotel.place_id: hotel for hotel in built.input.hotel_candidates}
    gaps = [node.start - node.earliest_arrival - node.rest for nodes in built.nodes for node in nodes]
    longest_gap = max(map(value, gaps), default=0)
    for gap in gaps:
        model.add(gap <= longest_gap)
    for day, nodes in zip(built.input.time_constraints.days, built.nodes, strict=True):
        selected = next((node for node in nodes if node.kind == "check_in" and value(node.present)), None)
        if selected is None:
            continue
        preferred = preferred_node_window(selected, day, hotels)
        if preferred is None:
            continue
        deviation = max(check_in_slack, abs(value(selected.start) - preferred[0]))
        for node in nodes:
            if node.kind == "check_in" and (window := preferred_node_window(node, day, hotels)):
                model.add_linear_constraint(
                    node.start, window[0] - deviation, window[0] + deviation,
                ).only_enforce_if(node.present)


def retime_route(built, incumbent, started, deadline, callback, *, timing_model=None):
    """Improve service times and breaks with the incumbent's stops and transfers fixed."""
    model = timing_model if timing_model is not None else built.model.clone()
    for selected in built.hotel_vars.values():
        if incumbent.value(selected):
            model.add(selected == 1)
    for arcs in built.arcs:
        for arc in arcs.values():
            if incumbent.value(arc):
                model.add(arc == 1)
    guard_schedule_timing(model, built, incumbent)
    model.maximize(built.utility)
    hint_solution(model, incumbent)
    retime_solver = cp_model.CpSolver()
    retime_solver.parameters.copy_from(incumbent.parameters)
    retime_solver.parameters.num_search_workers = 1
    retime_solver.parameters.num_full_subsolvers = 0
    retime_solver.log_callback = incumbent.log_callback
    if not callback.set_phase_limit(retime_solver, started, deadline):
        return incumbent, None
    status = retime_solver.solve(model, callback)
    improved = (status in SOLUTION_STATUSES
                and retime_solver.value(built.utility) > incumbent.value(built.utility))
    return (retime_solver if improved else incumbent), dict(
        status=retime_solver.status_name(status), improved=improved, seconds=retime_solver.wall_time)


def sparse_day(built, incumbent):
    candidates = []
    for index, (day, window) in enumerate(zip(built.input.time_constraints.days, built.windows, strict=True)):
        target = visit_preferences(day, built.input.target_activities_per_day)[0]
        if target is not None and full_day(*window):
            missing = target - incumbent.value(built.day_visit_counts[index])
            if missing > 0:
                candidates.append((missing, -index))
    return -max(candidates)[1] if candidates else None


def restrict_visit_insertions(model, built, incumbent, index):
    """Open a few nearby visit options on the least-filled full day."""
    nodes = built.nodes[index]
    selected_visits = {node.place_id for day in built.nodes for node in day
                       if node.kind == "visit" and incumbent.value(node.present)}
    matrix = built.input.travel_distance_matrix
    indices = {place: i for i, place in enumerate(matrix.locations)}
    stops = [indices[node.place_id] for node in nodes if incumbent.value(node.present)]
    def proximity(node):
        row = matrix.values[indices[node.place_id]]
        return min((row[stop] for stop in stops if row[stop] is not None), default=float("inf"))

    choices = [node for node in nodes if node.kind == "visit" and node.place_id not in selected_visits]
    target = visit_preferences(built.input.time_constraints.days[index], built.input.target_activities_per_day)[0]
    nearest = sorted(choices, key=lambda node: (proximity(node), -node.score, node.place_id))[:2 * target]
    opened = {node.key for node in nearest}
    for selected in built.hotel_vars.values():
        if incumbent.value(selected):
            model.add(selected == 1)
    for node in nodes:
        if node.key not in opened:
            model.add(node.present == incumbent.value(node.present))
    count = built.day_visit_counts[index]
    model.add(count > incumbent.value(count))


def improve_days(built, incumbent, started, deadline, callback, *, insert_on=None, late_check_in=None):
    """Reoptimize one day at a time, retaining all trip constraints and the global bound."""
    attempts = []
    def longest_gap(index):
        return max((incumbent.value(n.start-n.earliest_arrival-n.rest)
                    for n in built.nodes[index]), default=0)

    order = sorted(range(len(built.nodes)), key=longest_gap, reverse=True)
    places = {p.place_id: p for p in built.input.candidate_places}
    callback.global_bound = incumbent.best_objective_bound
    # Before locking other days, try exchanging stops across the entire trip.
    if late_check_in is not None:
        order = [late_check_in[0]]
    elif insert_on is not None:
        order = [insert_on]
    elif built.input.travel_distance_matrix.mode == "car":
        order.insert(0, None)
    legs = [edge[0] for day in built.edge_data for edge in day.values()]
    longest_leg = max(map(incumbent.value, legs), default=0)
    dense = sum(map(len, built.nodes)) >= 100
    for pos, index in enumerate(order):
        preparing = time.monotonic()
        remaining = deadline - preparing
        restricted = insert_on is not None or late_check_in is not None
        minimum = MIN_RESTRICTED_FOLLOWUP_SECONDS if restricted else MIN_DENSE_FOLLOWUP_SECONDS
        if remaining <= 0 or (dense and remaining < minimum):
            break
        limit = remaining/2 if index is None else remaining/(len(order)-pos)
        local_deadline = preparing + limit
        if dense and limit < minimum:
            continue
        model = built.model.clone()
        if index is None:
            compact_routes(model, built, places)
        else:
            fix_other_days(model, built, incumbent, index)
        if insert_on is not None:
            restrict_visit_insertions(model, built, incumbent, insert_on)
        if late_check_in is not None:
            _, selected, preferred = late_check_in
            for node in built.nodes[index]:
                model.add(node.present == incumbent.value(node.present))
            model.add_linear_constraint(selected.start, preferred - 30, preferred + 30)
        keep_route_quality(model, built, incumbent, insert_on=insert_on)
        model.add(built.utility > incumbent.value(built.utility))
        hint_solution(model, incumbent)
        local = cp_model.CpSolver()
        local.parameters.copy_from(incumbent.parameters)
        local.log_callback = incumbent.log_callback
        if not callback.set_phase_limit(local, started, local_deadline):
            continue
        status = local.solve(model, callback)
        improved = (status in (cp_model.FEASIBLE, cp_model.OPTIMAL)
                    and max(map(local.value, legs), default=0) <= longest_leg)
        attempts.append(dict(day=index+1 if index is not None else None, insertion=insert_on is not None,
                             check_in_reorder=late_check_in is not None,
                             status=local.status_name(status), improved=improved,
                             seconds=local.wall_time, response=local.response_stats()))
        if improved:
            incumbent = local
            longest_leg = max(map(incumbent.value, legs), default=0)
    return incumbent, attempts


def late_short_day_check_in(built, incumbent):
    hotels = {h.place_id: h for h in built.input.hotel_candidates}
    for i, day in enumerate(built.input.time_constraints.days):
        if full_day(*built.windows[i]):
            continue
        for node in built.nodes[i]:
            if node.kind != "check_in" or not incumbent.value(node.present):
                continue
            window = preferred_node_window(node, day, hotels)
            if window is not None and abs(incumbent.value(node.start) - window[0]) > 30:
                return i, node, window[0]
    return None


def keep_route_quality(model, built, incumbent, *, insert_on=None):
    """Limit trade-offs in the restricted route refinement against its incumbent."""
    value = incumbent.value
    if insert_on is None:
        model.add(built.travel <= value(built.travel))
        model.add(built.distance <= value(built.distance))
    else:
        transit_and_wait = built.travel + sum(built.day_waiting) - sum(built.day_rest)
        model.add(transit_and_wait <= value(transit_and_wait))
        # With extra stops, hold distance per stop to the incumbent's rate.
        stops = sum(node.present for nodes in built.nodes for node in nodes)
        before = value(stops)
        if before:
            model.add(before * built.distance <= value(built.distance) * stops)
    guard_schedule_timing(model, built, incumbent)
    if built.meal_priority is not None:
        model.add(built.meal_priority >= value(built.meal_priority))
    visits = sum(built.day_visit_counts)
    model.add(visits >= value(visits))
    daily_travel = [sum(edge[0] for edge in edges.values()) for edges in built.edge_data]
    busiest_route = max(map(value, daily_travel))
    for i, nodes in enumerate(built.nodes):
        if i != insert_on:
            model.add(daily_travel[i] <= busiest_route)
        day = built.input.time_constraints.days[i]
        visits_before = value(built.day_visit_counts[i])
        target = visit_preferences(day, built.input.target_activities_per_day)[0]
        minimum = min(target, visits_before) if target is not None and full_day(*built.windows[i]) else visits_before
        model.add(built.day_visit_counts[i] >= minimum)
        model.add(built.day_rest[i] >= value(built.day_rest[i]))
        for slot in day.meal_windows:
            selected = sum(n.present for n in nodes if n.meal == slot.type)
            model.add(selected >= value(selected))
        for _, miss in built.preference_misses[i]:
            model.add(miss <= value(miss))
    if insert_on is None and built.input.optimization.budget_profile == "economical":
        model.add(built.cost_midpoint_twice <= value(built.cost_midpoint_twice))


def fix_other_days(model, built, incumbent, index):
    for other, nodes in enumerate(built.nodes):
        if other == index:
            continue
        for arc in built.arcs[other].values():
            if incumbent.value(arc):
                model.add(arc == 1)
        for node in nodes:
            if incumbent.value(node.present):
                model.add(node.start == incumbent.value(node.start))
                model.add(node.rest == incumbent.value(node.rest))


def guard_budget_quality(model, built, incumbent, *, require_quality_gain=False):
    value = incumbent.value
    model.add(built.utility >= value(built.utility))
    model.add(built.travel <= value(built.travel))
    model.add(built.distance <= value(built.distance))
    guard_schedule_timing(model, built, incumbent, check_in_slack=30)
    # Keep a schedule that already fits the nominal amount inside that amount,
    # including when the user's hard budget has an explicit overrun allowance.
    amount = built.input.budget.amount
    if value(built.cost_max) <= amount:
        model.add(built.cost_max <= amount)
    if built.meal_priority is not None:
        model.add(built.meal_priority >= value(built.meal_priority))
    # Visit and meal score stay protected. Lodging can trade off against the
    # overall utility while meeting the same preference, route and pace bounds.
    for expression, _ in built.objective_components["S_places"][:2]:
        model.add(expression >= value(expression))
    if require_quality_gain:
        same_or_lower_cost = model.new_bool_var("budget_no_upgrade")
        model.add(built.cost_midpoint_twice <= value(built.cost_midpoint_twice)).only_enforce_if(same_or_lower_cost)
        model.add(built.utility > value(built.utility)).only_enforce_if(same_or_lower_cost.Not())
        model.add_hint(same_or_lower_cost, 1)
    for index, day in enumerate(built.input.time_constraints.days):
        for _, miss in built.preference_misses[index]:
            model.add(miss <= value(miss))
        nodes = built.nodes[index]
        for slot in day.meal_windows:
            chosen = sum(node.present for node in nodes if node.meal == slot.type)
            model.add(chosen >= value(chosen))
        count, busy = built.day_visit_counts[index], built.day_busy[index]
        target, maximum, busy_limit = visit_preferences(day, built.input.target_activities_per_day)
        before = value(count)
        model.add(count >= before)
        model.add(built.day_rest[index] >= value(built.day_rest[index]))
        if target is not None:
            deviation = abs(before - target)
            model.add_linear_constraint(count, max(0, target - deviation), target + deviation)
        if maximum is not None:
            model.add(count <= max(maximum, before))
        if busy_limit:
            model.add(busy <= max(busy_limit, value(busy)))


def raised_spending_floor(built, solver, started, deadline, callback, target):
    """Find how much this trip can spend, up to the raised target.

    Returns the plan that spends it and the floor, in half VND, for the search that
    follows. The gap between the two leaves room to choose stops by quality.
    """
    spending = built.model.clone()
    spending.maximize(clipped(spending, built.cost_midpoint_twice, 2 * target, "raised_spending"))
    spender = cp_model.CpSolver()
    spender.parameters.copy_from(solver.parameters)
    if (not callback.set_phase_limit(spender, started, deadline)
            or spender.solve(spending, callback) not in SOLUTION_STATUSES):
        return None, None
    reached = min(2 * target, spender.value(built.cost_midpoint_twice))
    accepted = {slot_key(item) for item in built.input.baseline.activities}
    shared = {key for members, _, _ in built.pass_purchases for key in members}
    # Shared tickets are left out, so this never exceeds what the accepted stops cost.
    before = sum(node.expected_twice for day, nodes in zip(built.input.time_constraints.days, built.nodes)
                 for node in nodes if node.kind in {"visit", "meal"} and node.place_id not in shared
                 and (day.day, node.place_id, node.kind, node.meal) in accepted)
    return spender, max(spending_floor(reached), min(before, reached))


def solve_edit(built, solver, started, deadline, callback):
    """Change an accepted itinerary: try a small neighbourhood first, then the full model."""
    model, p = built.model, built.input
    baseline = p.baseline
    accepted = {slot_key(item): item for item in baseline.activities}
    tags = {place.place_id: planning_place_tags(place) for place in p.candidate_places}
    meals = baseline_meals(baseline)
    requested = {*p.must_visit_place_ids, *p.revisit_counts}
    requested.update(item.with_place_id for item in baseline.replacements)
    requested.update(item.place_id for item in [*p.meal_requirements, *p.price_limits] if item.place_id)
    requested.update(place.place_id for place in p.candidate_places for item in p.visit_requirements
                     if matches_target(item, place.place_id, tags[place.place_id]))
    groups = replacement_groups(baseline)
    # New trip-wide settings reopen whole days, so unspent budget counts as in a new plan.
    # An edit of single stops keeps to them.
    spending = (baseline.adaptable_days and p.optimization.budget_profile == "utilization"
                and built.flexible_cost_inputs is not None and not isinstance(built.cost_midpoint_twice, int))
    raised = baseline.spending_target_vnd if spending else None
    objective = budget_search_utility(built) if spending else built.utility
    model.maximize(objective)
    seed = model.clone()
    # Without this hint the search can settle on another hotel and never return.
    for key, chosen in built.hotel_vars.items():
        if baseline.hotel_id is not None:
            for target in (model, seed):
                target.add_hint(chosen, key == baseline.hotel_id)
    for day, nodes in zip(p.time_constraints.days, built.nodes):
        for node in nodes:
            if node.kind not in {"visit", "meal"}:
                continue
            key = day.day, node.place_id, node.kind, node.meal
            item = accepted.get(key)
            for target in (model, seed):
                target.add_hint(node.present, item is not None)
                if item is not None:
                    target.add_hint(node.start, clock_minutes(item.start_time))
            open_meal = node.kind == "meal" and (day.day, node.meal) not in meals
            if (item is None and node.place_id not in requested and not open_meal
                    and day.day not in baseline.adaptable_days
                    and not any(fills_replacement(baseline, group, *key, tags[node.place_id]) for group in groups)):
                seed.add(node.present == 0)
    # repair_hint stays off: with several workers OR-Tools 9.15 can abort the process.
    incumbent = None
    if raised:
        # The accepted stops score best by design, so a price on unspent budget rarely moves
        # the search. Require the spending the candidates allow, then choose by quality.
        incumbent, floor = raised_spending_floor(
            built, solver, started, started + (deadline - started) * EDIT_SEED_SHARE, callback, raised)
        if incumbent is not None:
            model = model.clone()
            model.add(built.cost_midpoint_twice >= floor)
            hint_solution(model, incumbent)
    seeds = [seed]
    if (major := major_attractions(p)) and not any(item.place_id in major for item in baseline.activities):
        # Adding a half-day visit moves several stops at once, which the full search rarely
        # tries. Keep the accepted stops as the only other visits, keep every meal, and
        # allow cheaper restaurants to pay for the ticket.
        with_major = seed.clone()
        with_major.add(sum(node.present for nodes in built.nodes for node in nodes
                           if node.kind == "visit" and node.place_id in major) >= 1)
        for day, nodes in zip(p.time_constraints.days, built.nodes):
            paid = {node.meal: node.high for node in nodes
                    if (day.day, node.place_id, node.kind, node.meal) in accepted and node.meal}
            for meal in day.meal_windows:
                if (day.day, meal.type) in meals:
                    with_major.add(sum(node.present for node in nodes if node.meal == meal.type) >= 1)
            for node in nodes:
                if (node.kind not in {"visit", "meal"} or node.place_id in requested | major
                        or (day.day, node.place_id, node.kind, node.meal) in accepted):
                    continue
                if node.kind == "visit" or node.meal in paid and node.high >= paid[node.meal]:
                    with_major.add(node.present == 0)
        seeds.insert(0, with_major)
    for index, candidate in enumerate(seeds if incumbent is None else (), 1):  # Each further seed takes half a share more.
        seed_solver = cp_model.CpSolver()
        seed_solver.parameters.copy_from(solver.parameters)
        seed_deadline = started + (deadline - started) * EDIT_SEED_SHARE * (1 + index) / 2
        if callback.set_phase_limit(seed_solver, started, seed_deadline):
            if seed_solver.solve(candidate, callback) in SOLUTION_STATUSES:
                incumbent = seed_solver
                model.clear_hints()
                hint_solution(model, incumbent)
                break
    status = cp_model.UNKNOWN
    if callback.set_phase_limit(solver, started, deadline):
        status = solver.solve(model, callback)
    if incumbent is not None and (status not in SOLUTION_STATUSES
                                  or incumbent.value(objective) > solver.value(objective)):
        return incumbent, cp_model.FEASIBLE, "edit_seed"
    return solver, status, "edit" if status in SOLUTION_STATUSES else None


class CPSATPlanningEngine:
    async def plan(self, planning_input, *, search_deadline=None):
        result = await asyncio.to_thread(self.solve, planning_input, search_deadline=search_deadline)
        summary = result.model_summary
        log_execution(step="planning_engine", event_type="planning.solver_timing", phase="completed",
                      result={key: result.statistics[key] for key in (
                          "status", "build_time_seconds", "wall_time_seconds", "total_time_seconds",
                          "search_budget_seconds", "first_solution_seconds", "extraction_seconds", "model_validation",
                          "incumbent_stage")}
                      | {"variables": summary["total_variables"], "constraints": summary["total_constraints"],
                         "arcs": summary["counts"]["next"],
                         "meal_search_status": result.statistics["meal_search_status"],
                         "meal_search_seconds": result.statistics["meal_search_seconds"],
                         "quality_search_status": result.statistics["quality_search_status"],
                         "quality_search_seconds": result.statistics["quality_search_seconds"],
                         "quality_anchor_status": result.statistics["quality_anchor_status"],
                         "quality_anchor_seconds": result.statistics["quality_anchor_seconds"],
                         "retiming": result.statistics["retiming"],
                         "route_search": result.statistics["route_search"],
                         "budget_search_status": result.statistics["budget_search_status"],
                         "budget_search_seconds": result.statistics["budget_search_seconds"],
                         "budget_optimization": result.statistics["budget_optimization"],
                         "budget_gap": (result.metrics or {}).get("objective_components", {}).get("budget_gap"),
                         "expected_cost": (result.metrics or {}).get("expected_cost")})
        return result.itinerary

    def solve(self, planning_input, *, artifacts=None, progress=None, hint=None, search_deadline=None):
        started = time.monotonic()
        built = build_model(planning_input, log_edges=bool(artifacts))
        build_seconds = time.monotonic()-started
        if hint is not None and hint.status == "feasible":
            for di, nodes in enumerate(built.nodes):
                if di >= len(hint.days):
                    break
                activities = hint.days[di].activities
                choices = {(a.place_id, a.kind, a.meal_type): a for a in activities}
                for node in nodes:
                    if node.kind not in {"visit", "meal"}:
                        continue
                    activity = choices.get((node.place_id, node.kind, node.meal))
                    built.model.add_hint(node.present, int(activity is not None))
                    if activity:
                        hh, mm = map(int, activity.start_time.split(":"))
                        built.model.add_hint(node.start, hh*60+mm)
        summary = built.summary()
        folder = Path(artifacts) if artifacts else None
        if folder:
            folder.mkdir(parents=True, exist_ok=True)
            def save(name, data):
                (folder/name).write_text(json.dumps(data, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
            save("model_summary.json", summary)
            save("input.json", planning_input.model_dump(mode='json'))
            save("objective.json", built.objective_info)
            (folder/"constraints.log").write_text("\n".join(built.constraint_details)+"\n", encoding="utf-8")
            built.model.export_to_file(str(folder/"model.pbtxt"))
        if progress:
            progress({"event": "model_built", "summary": summary})
        solver = cp_model.CpSolver()
        budget = planning_input.solver_config.time_limit_seconds
        if search_deadline is not None:
            budget = max(0., min(budget, search_deadline - time.monotonic()))
        solver.parameters.random_seed = planning_input.solver_config.random_seed
        solver.parameters.num_search_workers = planning_input.solver_config.num_workers
        # Reserve workers for route and neighborhood improvements on large trips.
        refine = (planning_input.optimization.prefer_meals and len(built.nodes) >= 2
                  and sum(map(len, built.nodes)) >= 60 and solver.parameters.num_search_workers >= 4
                  and budget >= 15)
        if refine:
            solver.parameters.num_full_subsolvers = solver.parameters.num_search_workers // 2
        # Full probing can exhaust the short API deadline on dense routing circuits
        # before the search finds its first itinerary. Keep presolve and LP enabled.
        solver.parameters.cp_model_probing_level = 0
        solver.parameters.repair_hint = hint is not None
        solver.parameters.hint_conflict_limit = 100
        solver.parameters.log_search_progress = bool(folder)
        solver.parameters.log_to_stdout = False
        stop = threading.Event()
        def heartbeat():
            while not stop.wait(2):
                if progress:
                    progress({"event": "searching", "elapsed_seconds": time.monotonic()-started})
        thread = threading.Thread(target=heartbeat, daemon=True)
        native_stream = (folder/"solver.log").open("w", encoding="utf-8") if folder else None
        solutions = (folder/"solutions.jsonl").open("w", encoding="utf-8") if folder else None
        if native_stream:
            def log_native(line):
                native_stream.write(line if line.endswith("\n") else line+"\n")
                native_stream.flush()
            solver.log_callback = log_native
        callback = SolutionRecorder(built, solutions, progress)
        refinements = []
        retiming = None
        meal_search_seconds = 0.
        meal_search_status = None
        budget_search_seconds = 0.
        budget_search_status = None
        budget_search_day = None
        budget_proven = False
        anchor_solver = None
        anchor_seconds = 0.
        anchor_status = None
        timed_route, route_rounds, price_ceiling, value_ceiling = None, [], None, None
        pool_ceiling = None  # The same bound without the hard cap.
        ceiling_repeats = False  # Whether the ceilings let a restaurant serve several days.
        solved = built  # The model that `solver` holds values for.
        budget_choices = built.flexible_cost_inputs is not None and not isinstance(built.cost_midpoint_twice, int)
        value_check = (budget_choices and planning_input.optimization.target_budget_percent is None
                       and route_search_supported(planning_input) and budget >= MIN_ROUTE_SEARCH_SECONDS)
        utilization = planning_input.optimization.budget_profile == "utilization"
        economical = planning_input.optimization.budget_profile == "economical"
        dense = sum(map(len, built.nodes)) >= 100
        thread.start()
        try:
            search_started = time.monotonic()
            deadline = search_started + budget
            if search_deadline is not None:
                deadline = min(deadline, search_deadline)
            search_budget = max(0., deadline - search_started)
            editing = planning_input.baseline is not None
            meal_incumbent = None
            meal_stage = None
            misses = [miss for day in built.preference_misses for pref, miss in day if not pref.is_hard]
            nodes = sum(map(len, built.nodes))
            if (hint is None and nodes >= MIN_CEILING_NODES
                    and search_budget >= MIN_ROUTE_SEARCH_SECONDS and not built.preflight_issues
                    and route_search_supported(built.input)):
                if budget_choices:
                    repeats_allowed = built.input.optimization.allow_restaurant_repeats
                    for ceiling_repeats in (False, True) if repeats_allowed else (False,):
                        price_ceiling = spending_ceiling(
                            built, SPENDING_CEILING_SECONDS, solver.parameters.random_seed, repeats=ceiling_repeats)
                        if price_ceiling is not None:
                            break
                    if price_ceiling is not None and price_ceiling * 2 < budget_floor_twice(built.input):
                        pool_ceiling = spending_ceiling(built, SPENDING_CEILING_SECONDS, solver.parameters.random_seed,
                                                        repeats=ceiling_repeats, capped=False)
                # A pool that can reach the target needs a second bound after the search.
                prove_value = price_ceiling is not None and price_ceiling * 2 >= budget_floor_twice(built.input)
                route_deadline = deadline - (VALUE_CEILING_SECONDS if prove_value else 0)
                if not dense:
                    route_deadline = search_started + search_budget * SEED_ROUTE_SHARE
                if nodes >= MIN_ROUTE_NODES:
                    timed_route, route_rounds = search_routes(
                        built, solver.parameters, search_started, route_deadline, callback)
                if timed_route is not None and not dense:
                    seeded = seed_full_model(built, timed_route, solver.parameters, search_started, min(
                        deadline, time.monotonic() + SEED_MODEL_SECONDS), callback)
                    if seeded is not None:
                        timed_route, meal_incumbent, meal_stage = None, seeded, "route_seed"
                        meal_search_status = "FEASIBLE"
            global_solver, main_ran, quality_status = solver, False, cp_model.UNKNOWN
            final_deadline = deadline
            if value_check and timed_route is None and deadline - time.monotonic() >= MIN_VALUE_RESERVE_SECONDS:
                deadline -= VALUE_CHECK_SECONDS  # Taken from the phases below, not added to the limit.
            if editing:
                solver, status, incumbent_stage = solve_edit(built, solver, search_started, deadline, callback)
                global_solver, main_ran, quality_status = solver, True, status
            elif timed_route is not None:
                solved, solver = timed_route.built, timed_route.solver
                status, incumbent_stage = cp_model.FEASIBLE, "route_search"
                if solved.meal_priority is not None:
                    complete = solver.value(solved.meal_priority) == solved.meal_priority_upper
                    meal_search_status = "OPTIMAL" if complete else "FEASIBLE"
            else:
                if built.meal_priority is not None and search_budget >= 1:
                    meal_deadline = search_started + search_budget * .6
                    short_seed = False
                    if dense and meal_incumbent is None and search_budget >= 8:
                        short_seed = search_budget < 15
                        # Short dense runs could spend the rest of the meal window
                        # starting a second presolve (RCA 10 s car/short days).
                        seed_deadline = meal_deadline if short_seed else search_started + search_budget * .22
                        seed_model = built.model.clone()
                        restrict_meal_seed(seed_model, built)
                        seed_model.maximize(meal_seed_objective(built, misses, budget_choices and utilization))
                        seed_solver = cp_model.CpSolver()
                        seed_solver.parameters.copy_from(solver.parameters)
                        if callback.set_phase_limit(seed_solver, search_started, seed_deadline):
                            seed_status = seed_solver.solve(seed_model, callback)
                            meal_search_seconds = seed_solver.wall_time
                            # Restricted optimality or infeasibility does not prove
                            # the same result in the full meal model.
                            meal_search_status = "UNKNOWN"
                            if seed_status in SOLUTION_STATUSES:
                                meal_incumbent, meal_stage = seed_solver, "seed"
                                meal_search_status = "FEASIBLE"
                    if meal_incumbent is not None and meal_incumbent.value(built.meal_priority) == built.meal_priority_upper:
                        meal_search_status = "OPTIMAL"
                    elif meal_deadline - time.monotonic() >= (search_budget * .35 if short_seed else MIN_DENSE_FOLLOWUP_SECONDS):
                        meal_model = built.model.clone()
                        meal_model.maximize(built.meal_priority)
                        if meal_incumbent is not None:
                            hint_solution(meal_model, meal_incumbent)
                        meal_solver = cp_model.CpSolver()
                        meal_solver.parameters.copy_from(solver.parameters)
                        if callback.set_phase_limit(meal_solver, search_started, meal_deadline):
                            meal_status = meal_solver.solve(meal_model, callback)
                            meal_search_seconds += meal_solver.wall_time
                            meal_search_status = meal_solver.status_name(meal_status)
                            if meal_status in SOLUTION_STATUSES and (
                                    meal_incumbent is None or incumbent_rank(built, meal_solver) > incumbent_rank(built, meal_incumbent)):
                                meal_incumbent, meal_stage = meal_solver, "meal"
                    if meal_incumbent is not None:
                        priority = meal_incumbent.value(built.meal_priority)
                        built.model.add(built.meal_priority >= priority)
                        if budget_choices and utilization and misses and priority == built.meal_priority_upper:
                            built.model.add(sum(misses) <= meal_incumbent.value(sum(misses)))
                        hint_solution(built.model, meal_incumbent)
                preparing = time.monotonic()
                remaining = deadline - preparing
                if budget_choices and dense and meal_incumbent is not None and remaining >= 12:
                    anchor_deadline = preparing + remaining * .36
                    anchor_solver = cp_model.CpSolver()
                    anchor_solver.parameters.copy_from(solver.parameters)
                    built.model.maximize(budget_quality_utility(built) if utilization else built.utility)
                    if callback.set_phase_limit(anchor_solver, search_started, anchor_deadline):
                        status = anchor_solver.solve(built.model, callback)
                        anchor_seconds = anchor_solver.wall_time
                        anchor_status = anchor_solver.status_name(status)
                        if status in SOLUTION_STATUSES and incumbent_rank(built, anchor_solver) >= incumbent_rank(built, meal_incumbent):
                            hint_solution(built.model, anchor_solver)
                            # Utilization prices spending against quality in the main objective.
                            if not utilization:
                                guard_budget_quality(built.model, built, anchor_solver, require_quality_gain=True)
                        else:
                            anchor_solver = None
                    else:
                        anchor_solver = None
                preparing = time.monotonic()
                remaining = deadline - preparing
                main_deadline = deadline
                reserve_exact_budget = budget_choices and (
                    (not dense and utilization and remaining >= 1) or (dense and remaining >= 12))
                if reserve_exact_budget:
                    main_deadline = preparing + remaining * .84
                elif refine and not budget_choices and meal_incumbent is not None:
                    share = .5 if planning_input.travel_distance_matrix.mode == "car" else .75
                    # Keep the existing split when the reserved tail can start a
                    # follow-up. Without an incumbent let the main solve run.
                    if remaining * (1 - share) >= MIN_DENSE_FOLLOWUP_SECONDS:
                        main_deadline = preparing + remaining * share
                reserve_retiming = dense and meal_incumbent is not None and remaining >= 3
                if reserve_retiming:
                    main_deadline = min(main_deadline, deadline - MIN_DENSE_FOLLOWUP_SECONDS)
                # A short economical solve needs a usable quality incumbent before
                # the guarded search can spend on an upgrade.
                budget_main = budget_choices and (not economical or not dense or anchor_solver is not None)
                timing_model = built.model.clone() if budget_main and reserve_retiming else None
                if budget_main:
                    built.model.maximize(budget_search_utility(built, anchor_solver.value if anchor_solver is not None else None))
                main_ran = callback.set_phase_limit(solver, search_started, main_deadline)
                status = solver.solve(built.model, callback) if main_ran else cp_model.UNKNOWN
                quality_status = status
                global_solver = solver
                incumbent_stage = "main" if status in SOLUTION_STATUSES else None
                fallback = anchor_solver or meal_incumbent
                if fallback is not None and (status == cp_model.UNKNOWN or (
                        status in SOLUTION_STATUSES and incumbent_rank(built, fallback) > incumbent_rank(built, solver))):
                    status, solver = cp_model.FEASIBLE, fallback
                    incumbent_stage = "anchor" if anchor_solver is not None else meal_stage
                if reserve_retiming and status in SOLUTION_STATUSES and time.monotonic() < deadline:
                    # Use the reserved tail or a bounded share of an existing refinement window.
                    now = time.monotonic()
                    retime_deadline = min(deadline, now + max(MIN_DENSE_FOLLOWUP_SECONDS, (deadline - now) / 3))
                    retimed, retiming = retime_route(
                        built, solver, search_started, retime_deadline, callback, timing_model=timing_model)
                    if retimed is not solver:
                        solver, incumbent_stage, status = retimed, "retiming", cp_model.FEASIBLE
                    late_check_in = late_short_day_check_in(built, solver)
                    if late_check_in is not None and deadline - time.monotonic() >= MIN_RESTRICTED_FOLLOWUP_SECONDS:
                        rescheduled, refinements = improve_days(
                            built, solver, search_started, deadline, callback, late_check_in=late_check_in)
                        if rescheduled is not solver:
                            solver, incumbent_stage, status = rescheduled, "refinement", cp_model.FEASIBLE
                    elif (not reserve_exact_budget and deadline - time.monotonic() >= MIN_RESTRICTED_FOLLOWUP_SECONDS
                            and (index := sparse_day(built, solver)) is not None):
                        augmented, refinements = improve_days(
                            built, solver, search_started, deadline, callback, insert_on=index)
                        if augmented is not solver:
                            solver, incumbent_stage, status = augmented, "refinement", cp_model.FEASIBLE
                if budget_choices and status in SOLUTION_STATUSES:
                    _, old_budget = budget_diagnostics(built, solver.value)
                    budget_proven = not any(old_budget.values())
                    if not budget_proven and deadline - time.monotonic() > (MIN_RESTRICTED_FOLLOWUP_SECONDS if dense else 0):
                        budget_model = built.model.clone()
                        hint_solution(budget_model, solver)
                        guard_budget_quality(budget_model, built, solver, require_quality_gain=(
                            economical or anchor_solver is not None and not utilization))
                        if old_budget["budget_gap"] == 0:
                            budget_model.add(built.cost_midpoint_twice <= solver.value(built.cost_midpoint_twice))
                        if dense:
                            day_costs, weights = built.flexible_cost_inputs
                            active = [i for i, weight in enumerate(weights) if weight]
                            if active:
                                index = min(active, key=lambda i: solver.value(day_costs[i]) / weights[i])
                                budget_search_day = built.input.time_constraints.days[index].day
                                fix_other_days(budget_model, built, solver, index)
                        budget_model.minimize(add_budget_priority(built, budget_model, solver.value))
                        budget_solver = cp_model.CpSolver()
                        budget_solver.parameters.copy_from(solver.parameters)
                        if callback.set_phase_limit(budget_solver, search_started, deadline):
                            budget_status = budget_solver.solve(budget_model, callback)
                            budget_search_seconds = budget_solver.wall_time
                            budget_search_status = budget_solver.status_name(budget_status)
                            budget_proven = budget_status == cp_model.OPTIMAL and budget_search_day is None
                            if budget_status in SOLUTION_STATUSES:
                                _, new = budget_diagnostics(built, budget_solver.value)
                                if (new["budget_gap"], new["flexible_balance"]) < (old_budget["budget_gap"], old_budget["flexible_balance"]):
                                    solver, incumbent_stage = budget_solver, "exact_budget"
                elif refine and status == cp_model.FEASIBLE and time.monotonic() < deadline:
                    before = solver
                    solver, attempts = improve_days(built, solver, search_started, deadline, callback)
                    refinements.extend(attempts)
                    if solver is not before:
                        incumbent_stage = "refinement"
            if value_check and status in SOLUTION_STATUSES and timed_route is None:
                replacement = replace_poor_value(
                    built, solver, solver.parameters, search_started, final_deadline, callback)
                if replacement is not None:
                    solved, solver, status = replacement.built, replacement.solver, cp_model.FEASIBLE
                    incumbent_stage = "value_check"
            if budget_choices and status in SOLUTION_STATUSES and price_ceiling is not None:
                floor = budget_floor_twice(built.input)
                if solver.value(solved.cost_midpoint_twice) < floor <= price_ceiling * 2:
                    scores = {hotel.place_id: hotel.score for hotel in built.input.hotel_candidates}
                    kept = next((scores[key] for key, var in solved.hotel_vars.items() if solver.value(var)), 0)
                    caps = [max(visit_preferences(day, built.input.target_activities_per_day)[0] or 0, solver.value(count))
                            for day, count in zip(built.input.time_constraints.days, solved.day_visit_counts)]
                    value_ceiling = spending_ceiling(
                        built, min(VALUE_CEILING_SECONDS, max(.05, final_deadline - time.monotonic())),
                        solver.parameters.random_seed, visit_caps=caps, repeats=ceiling_repeats,
                        hotels={key for key in solved.hotel_vars.keys() | built.hotel_vars.keys() if scores[key] >= kept})
        finally:
            stop.set()
            thread.join()
            if solutions:
                solutions.close()
            if native_stream:
                native_stream.close()
        if status == cp_model.OPTIMAL and (
                built.meal_priority is not None and meal_search_status != "OPTIMAL"
                and solver.value(built.meal_priority) != built.meal_priority_upper
                or budget_choices and not budget_proven):
            status = cp_model.FEASIBLE
        native_status = solver.status_name(status)
        extraction_started = time.monotonic()
        itinerary, metrics = extract_itinerary(solved, solver, native_status)
        if native_status == "INFEASIBLE" and (editing or planning_input.visit_requirements):
            seconds = CONFLICT_SECONDS if search_deadline is None else min(
                CONFLICT_SECONDS, search_deadline - time.monotonic())
            if seconds > 0:
                itinerary.diagnostics.unsatisfied_constraints.extend(
                    f"edit_conflict: {key}" for key in explain_conflict(planning_input, seconds))
        if native_status == "INFEASIBLE":
            known = itinerary.diagnostics.unsatisfied_constraints
            known.extend(detail for day, role in meals_needing_repeats(planning_input)
                         if (detail := f"meal_provider_missing: day {day} has no usable {role} provider") not in known)
        budget_optimization = None
        floor = budget_floor_twice(built.input)
        if metrics is not None and floor is not None:
            pool_bound, count_bound = budget_pool_cost_upper_bound(built)
            if metrics["expected_cost"] * 2 >= floor:
                reason = "target_reached"
            elif pool_bound is not None and pool_bound * 2 < floor:
                reason = "candidate_cost_envelope_below_target"
            elif count_bound is not None and count_bound * 2 < floor:
                reason = "daily_activity_count_envelope_below_target"
            elif pool_ceiling is not None and pool_ceiling * 2 < floor:
                reason = "candidate_ceiling_below_target"
            elif price_ceiling is not None and price_ceiling * 2 < floor:
                reason = "repeat_ceiling_below_target" if ceiling_repeats else "price_range_ceiling_below_target"
            elif value_ceiling is not None and value_ceiling * 2 < floor and not ceiling_repeats:
                reason = "quality_ceiling_below_target"
            elif timed_route is not None:
                reason = "no_better_value_found_at_target"
            elif budget_search_status == "OPTIMAL" and budget_search_day is None:
                reason = "below_target_under_incumbent_guardrails"
            else:
                reason = "budget_search_incomplete"
            proof = PROVEN_BUDGET_REASONS.get(reason)
            upper_percent = round(100 * metrics["total_cost"]["max"] / built.input.budget.amount, 1)
            used_percent = round(100 * metrics["expected_cost"] / built.input.budget.amount, 1)
            budget_optimization = dict(reason=reason, target_floor_vnd=floor / 2,
                target_status=("reached" if reason == "target_reached" else "proven_infeasible" if proof
                               else "not_found_within_deadline"),
                proof_scope=proof, used_percent=used_percent, upper_percent=upper_percent, quality_ceiling_vnd=value_ceiling,
                optimistic_pool_upper_vnd=pool_bound, optimistic_count_upper_vnd=count_bound,
                anchored=anchor_solver is not None, guarded_status=budget_search_status, guarded_day=budget_search_day,
                price_ceiling_vnd=price_ceiling,
                price_range_vnd=metrics["total_cost"]["max"] - metrics["expected_cost"],
                unspent_under_cap_vnd=built.input.budget.amount - metrics["total_cost"]["max"],
                upper_within_budget=metrics["total_cost"]["max"] <= built.input.budget.amount,
                has_explicit_place_requirements=bool(built.input.must_visit_place_ids or built.input.required_place_groups
                                                     or built.input.meal_requirements or built.input.price_limits))
            metrics["budget_optimization"] = budget_optimization
            if reason != "target_reached":
                itinerary.diagnostics.warnings.extend([reason, budget_shortfall_message(budget_optimization, built.input.budget.amount)])
        elif floor is not None:
            reason = {
                "INFEASIBLE": "no_itinerary_under_hard_constraints",
                "UNKNOWN": "budget_search_incomplete",
            }.get(native_status, "solver_error")
            budget_optimization = dict(reason=reason, target_floor_vnd=floor / 2)
        extraction_seconds = time.monotonic()-extraction_started
        has_solution = native_status in {"OPTIMAL", "FEASIBLE"}
        main_seconds = global_solver.wall_time if main_ran else 0.
        stats = dict(status=native_status, incumbent_stage=incumbent_stage,
            wall_time_seconds=(meal_search_seconds + anchor_seconds + main_seconds + budget_search_seconds
                               + (retiming["seconds"] if retiming else 0.)
                               + sum(r["search_seconds"] + r["timing_seconds"] for r in route_rounds) + sum(r["seconds"] for r in refinements)),
            meal_search_status=meal_search_status, meal_search_seconds=meal_search_seconds,
            budget_search_status=budget_search_status, budget_search_seconds=budget_search_seconds,
            budget_search_day=budget_search_day,
            budget_optimization=budget_optimization,
            quality_search_status=global_solver.status_name(quality_status), quality_search_seconds=main_seconds,
            quality_anchor_status=anchor_status, quality_anchor_seconds=anchor_seconds,
            retiming=retiming, route_search=route_rounds, refinements=refinements, conflicts=global_solver.num_conflicts if main_ran else 0,
            build_time_seconds=build_seconds, total_time_seconds=time.monotonic()-started,
            search_budget_seconds=search_budget, first_solution_seconds=callback.first_solution_seconds,
            extraction_seconds=extraction_seconds,
            branches=global_solver.num_branches if main_ran else 0, callback_solutions=callback.count,
            objective_value=global_solver.objective_value if quality_status in (cp_model.OPTIMAL, cp_model.FEASIBLE) else None,
            final_utility_integer=solver.value(solved.utility) if has_solution else None,
            best_objective_bound=global_solver.best_objective_bound if main_ran and quality_status != cp_model.MODEL_INVALID else None,
            model_validation=built.model.validate(), response=global_solver.response_stats() if main_ran else None)
        if folder:
            save("solver_result.json", dict(statistics=stats, metrics=metrics,
                selected_variables={var.name: solver.value(solved.model.get_int_var_from_proto_index(index))
                    for index, var in enumerate(solved.model.proto.variables)
                    if has_solution and var.name.startswith(("visit[", "meal[", "hotel[", "next[", "start["))
                    and solver.value(solved.model.get_int_var_from_proto_index(index)) != 0}))
            save("itinerary.json", itinerary.model_dump(mode="json"))
        if progress:
            progress({"event": "finished", **stats})
        return SolveResult(itinerary, native_status, metrics, stats, summary, solved.objective_info)
