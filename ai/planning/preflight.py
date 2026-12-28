"""Necessary conditions for the existing model, using its eligible nodes and arcs."""
from collections import defaultdict

from ortools.graph.python.max_flow import SimpleMaxFlow

from ai.planning.constraints import (
    budget_limit, cost_group, cost_in_scope, is_restaurant, meal_score, opening_windows, pass_by_place,
)
from ai.planning.meal_requirements import trip_meal_limit
from ai.planning.scheduling_policy import day_bounds
from shared.contracts import clock_minutes


def reachable(edges, root):
    seen = {root}
    pending = [root]
    while pending:
        for target in edges.get(pending.pop(), ()):
            if target not in seen:
                seen.add(target)
                pending.append(target)
    return seen


def visit_capacity_conflict(visit_days, capacity):
    """Find a group of required visits sharing too few slots across days."""
    if not visit_days:
        return None
    flow = SimpleMaxFlow()
    source, sink = 0, 1
    visits = {number: pid for number, pid in enumerate(visit_days, 2)}
    days = {day: i for i, day in enumerate(capacity, len(visits) + 2)}
    for day, i in days.items():
        flow.add_arc_with_capacity(i, sink, capacity[day])
    for i, pid in visits.items():
        flow.add_arc_with_capacity(source, i, 1)
        for day in sorted(visit_days[pid]):
            # Keep each visit with all its eligible days in the minimum cut.
            flow.add_arc_with_capacity(i, days[day], len(visits) + 1)
    if flow.solve(source, sink) != flow.OPTIMAL or flow.optimal_flow() == len(visits):
        return None
    cut = set(flow.get_source_side_min_cut())
    places = [pid for i, pid in visits.items() if i in cut]
    affected = [day for day, i in days.items() if i in cut]
    slots = sum(capacity[day] for day in affected)
    return (f"visit_capacity_conflict: days {affected} provide at most {slots} slots "
            f"after required meals for {len(places)} required visits: {', '.join(places)}")


def meals_needing_repeats(p):
    """Mandatory meals left without a restaurant of their own, although one serves that slot."""
    options = {}
    for day in p.time_constraints.days:
        start, end = day_bounds(day)
        for meal in day.meal_windows:
            if not meal.required:
                continue
            left, right = max(start, clock_minutes(meal.start)), min(end, clock_minutes(meal.end))
            options[day.day, meal.type] = [
                place.place_id for place in p.candidate_places
                if is_restaurant(place) and place.place_id not in p.avoid_place_ids and meal_score(place, meal.type) is not None
                and any(min(right, close) - max(left, open_) >= max(place.visit_duration_typical, meal.duration_minutes)
                        for open_, close in opening_windows(place.opening_hours, day.date, always_open=place.always_open))]
    served = {}

    def assign(slot, tried):
        for key in options[slot]:
            if key in tried:
                continue
            tried.add(key)
            limit, users = trip_meal_limit(p, key), served.setdefault(key, [])
            if limit is None or len(users) < limit:
                users.append(slot)
                return True
            for other in list(users):
                if assign(other, tried):
                    users[users.index(other)] = slot
                    return True
        return False

    return [slot for slot in options if options[slot] and not assign(slot, set())]


def infeasibility_details(built):
    p = built.input
    issues = []
    available = defaultdict(list)
    routable = defaultdict(list)
    hotels = set(built.hotel_vars)
    required_costs, tickets = {}, pass_by_place(p)
    capacity = {}
    visit_days = defaultdict(set)
    service_minutes = {}
    day_minutes = {}
    usable_variables = set()
    matrix = p.travel_time_matrix
    invalid_locations = {pid for index, pid in enumerate(matrix.locations) if matrix.values[index][index] is None}
    for day, nodes, edges in zip(p.time_constraints.days, built.nodes, built.edge_data, strict=True):
        earliest, latest = day_bounds(day)
        day_minutes[day.day] = latest - earliest - (day.rest_minutes.value if day.rest_minutes.is_hard else 0)
        eligible = {i for i, node in enumerate(nodes, 2)
                    if node.place_id not in p.avoid_place_ids
                    and any(min(z, latest) - max(a, earliest) >= node.duration for a, z in node.windows)}
        forward, reverse = defaultdict(list), defaultdict(list)
        for source, target in edges:
            if ((source == 0 or (source in eligible and nodes[source - 2].place_id not in invalid_locations))
                    and (target == 1 or (target in eligible and nodes[target - 2].place_id not in invalid_locations))):
                forward[source].append(target)
                reverse[target].append(source)
        connected = reachable(forward, 0) & reachable(reverse, 1)
        usable = [nodes[i - 2] for i in eligible & connected]
        for i in eligible:
            available[nodes[i - 2].place_id].append(nodes[i - 2])
        for node in usable:
            routable[node.place_id].append(node)
            usable_variables.add(node.present.index)
            if node.kind == "visit":
                visit_days[node.place_id].add(day.day)
                service_minutes[node.place_id] = node.duration
        if 1 not in connected:
            issues.append(f"routing_unavailable: day {day.day} has no path from start to end")
        if day.day in {1, p.hotel_nights + 1} and hotels:
            service = "check_in" if day.day == 1 else "check_out"
            hotels.intersection_update(n.place_id for n in usable if n.kind == service)
        counts = day.target_activity_count
        required = [meal.type for meal in day.meal_windows if meal.required]
        lower = max(len(required), counts.min.value if counts.min.is_hard else 0,
                    counts.target.value if counts.target.is_hard else 0)
        upper = min(counts.max.value if counts.max.is_hard else len(nodes) + lower,
                    counts.target.value if counts.target.is_hard else len(nodes) + lower)
        capacity[day.day] = max(0, upper - len(required))
        if lower > upper:
            issues.append(f"activity_count_conflict: day {day.day} requires at least {lower} activities "
                          f"({len(required)} required meals), but allows at most {upper}")
        elif lower > sum(n.kind in {"visit", "meal", "hotel_breakfast"} for n in usable):
            issues.append(f"candidate_shortage: day {day.day} cannot supply {lower} activities")
        for role in required:
            if not any(n.meal == role for n in usable):
                issues.append(f"meal_provider_missing: day {day.day} has no usable {role} provider")
    if built.hotel_vars and not hotels:
        issues.append("hotel_unavailable: no single hotel can provide both required stay services")
    usable_variables.update(built.hotel_vars[pid].index for pid in hotels)
    for code, label, minimum, providers in built.coverage_requirements:
        possible = sum(any(choice.index in usable_variables for choice in group) for group in providers)
        if possible < minimum:
            issues.append(f"{code}: {label} needs {minimum} providers or slots, at most {possible} can be used")
    required_ids = dict.fromkeys(p.must_visit_place_ids)
    if not p.optimization.allow_optional_places_to_be_skipped:
        required_ids.update(dict.fromkeys(place.place_id for place in p.candidate_places if not is_restaurant(place)))
    for pid in required_ids:
        if pid not in available:
            issues.append(f"must_visit_unavailable: {pid} has no usable time window")
        elif pid not in routable:
            issues.append(f"routing_unavailable: no path through required place {pid}")
        else:
            cost = min(n.high if cost_in_scope(p.budget, cost_group(n.kind, n.budget_category)) else 0
                       for n in routable[pid])
            # Required places on one ticket may all fit a single purchase.
            required_costs[tickets[pid].product_key if pid in tickets else pid] = cost
    if conflict := visit_capacity_conflict({pid: visit_days[pid] for pid in required_ids if visit_days[pid]}, capacity):
        issues.append(conflict)
    forced_visits = defaultdict(list)
    for pid in required_ids:
        if len(visit_days[pid]) == 1:
            day, = visit_days[pid]
            forced_visits[day].append(pid)
    for day, places in sorted(forced_visits.items()):
        service = sum(service_minutes[pid] for pid in places)
        if service > day_minutes[day]:
            issues.append(f"visit_time_conflict: day {day} has {day_minutes[day]} minutes after hard rest, "
                          f"but required visits need at least {service}: {', '.join(places)}")
    limit = budget_limit(p.budget)
    if limit is not None and sum(required_costs.values()) > limit:
        issues.append(f"budget_conflict: required places cost at least {sum(required_costs.values())} "
                      f"on the budget's max-price basis, above {limit}")
    return issues
