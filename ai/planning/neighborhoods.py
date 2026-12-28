"""Turn a route order into a CP-SAT solution of the original constraints."""
from collections import defaultdict
from dataclasses import dataclass
import time

from ortools.sat.python import cp_model

from ai.planning.constraints import (
    add_pass_purchases, budget_floor_twice, budget_limit, legacy_transport_rate, pass_by_place,
)
from ai.planning.objectives import budget_search_utility, search_value
from ai.planning.scheduling_policy import day_bounds
from ai.planning.solvers.alns import RouteSearch
from ai.planning.solvers.cp_sat import build_model

# Shares of the search window and temperatures: a first feasible order, the main
# search, then small improvements. Every round uses the same objective.
ROUNDS = (("first", .4, .03), ("main", .75, .02), ("polish", 1., .004))
MIN_TIMING_SECONDS = .4
# Later moves rarely change lodging, because the stops around it are already
# tuned. Try several hotels briefly, keep the best two, then commit to one.
HOTEL_TRIALS = ((6, .15), (2, .3))


@dataclass
class TimedRoute:
    built: object
    solver: object
    rank: tuple  # See service_rank.


def time_order(planning_input, hotel, days, weights):
    """Build the model with only the chosen stops and pin their order."""
    built = build_model(planning_input, pool=[set(keys) for keys in days], hotels={hotel} if hotel else set())
    for keys, nodes, arcs in zip(days, built.nodes, built.arcs, strict=True):
        numbers = {node.key: index for index, node in enumerate(nodes, 2)}
        stops = [0, *(numbers[key] for key in keys), 1]
        for edge in zip(stops, stops[1:]):
            if edge not in arcs:
                return None
            built.model.add(arcs[edge] == 1)
    target = built.utility
    if built.flexible_cost_inputs is not None:
        # Shares describe the whole candidate pool, not the few stops kept here.
        built.flexible_cost_inputs = built.flexible_cost_inputs[0], weights
        if not isinstance(built.cost_midpoint_twice, int):
            target = budget_search_utility(built)
    built.model.maximize(target)
    return built


def service_rank(built, solver):
    """Meals and distinct restaurants first, then the value every phase searches for."""
    priority = solver.value(built.meal_priority) if built.meal_priority is not None else 0
    return priority, search_value(built, solver.value)


def timed(built, solver):
    return TimedRoute(built, solver, service_rank(built, solver))


def replace_poor_value(built, solver, parameters, started, deadline, callback):
    """Apply the same value check to a schedule found by the full model."""
    p, orders = built.input, []
    for nodes, arcs in zip(built.nodes, built.arcs, strict=True):
        following = {i: j for (i, j), arc in arcs.items() if solver.value(arc)}
        keys, current = [], following.get(0, 1)
        while current != 1:
            keys.append(nodes[current-2].key)
            current = following[current]
        orders.append(tuple(keys))
    hotel = next((key for key, var in built.hotel_vars.items() if solver.value(var)), None)
    search = RouteSearch(built, seed=parameters.random_seed)
    if not all(key in data["costs"] for data, keys in zip(search.day_data, orders) for key in keys):
        return None
    hotel, days, swaps = search.drop_poor_value(hotel, tuple(orders), deadline-MIN_TIMING_SECONDS/2, keep_ties=True)
    if not swaps:
        return None
    weights = built.flexible_cost_inputs[1] if built.flexible_cost_inputs is not None else None
    candidate = time_order(p, hotel, days, weights)
    if candidate is None:
        return None
    replacement = cp_model.CpSolver()
    replacement.parameters.copy_from(parameters)
    if not callback.set_phase_limit(replacement, started, deadline):
        return None
    if replacement.solve(candidate.model) not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return None
    route = timed(candidate, replacement)
    return route if route.rank >= service_rank(built, solver) else None


def seed_full_model(built, route, parameters, started, deadline, callback):
    """Replay a timed route in the full model so the CP-SAT phases can start from it."""
    model = built.model.clone()
    for nodes, arcs, chosen in zip(built.nodes, built.arcs, route.built.nodes, strict=True):
        numbers = {node.key: index for index, node in enumerate(nodes, 2)}
        stops = [node for node in chosen if route.solver.value(node.present)]
        stops.sort(key=lambda node: route.solver.value(node.start))
        order = [0, *(numbers[node.key] for node in stops), 1]
        path = set(zip(order, order[1:]))
        if not path <= arcs.keys():
            return None
        for edge, arc in arcs.items():
            model.add(arc == (edge in path))
        for node, small in ((node, next((item for item in stops if item.key == node.key), None)) for node in nodes):
            model.add(node.present == (small is not None))
            if small is not None:
                model.add_hint(node.start, route.solver.value(small.start))
    model.maximize(built.utility)
    solver = cp_model.CpSolver()
    solver.parameters.copy_from(parameters)
    solver.parameters.repair_hint = False
    if not callback.set_phase_limit(solver, started, deadline):
        return None
    return solver if solver.solve(model, callback) in (cp_model.OPTIMAL, cp_model.FEASIBLE) else None


def search_routes(built, parameters, started, deadline, callback):
    """Alternate local search with exact timing. Returns None if no order is feasible."""
    p = built.input
    search = RouteSearch(built, seed=parameters.random_seed)
    weights = built.flexible_cost_inputs[1] if built.flexible_cost_inputs is not None else None
    options = [(search.cost(hotel, days), hotel, days) for hotel in (search.hotels or (None,))
               if (days := search.construct(hotel)) is not None]
    if not options:
        return None, []
    begun, best, rounds = time.monotonic(), None, []
    options.sort(key=lambda option: option[0])
    for keep, share in HOTEL_TRIALS if len(options) > 1 else ():
        options = options[:keep]
        until = begun+share*(deadline-begun)
        for position, (_, hotel, days) in enumerate(options):
            now = time.monotonic()
            hotel, days, value, _ = search.run(hotel, days, now+(until-now)/(len(options)-position), temperature=.04)
            options[position] = value, hotel, days
        options.sort(key=lambda option: option[0])
    _, hotel, days = options[0]
    trials = time.monotonic()-begun
    reserve = MIN_TIMING_SECONDS
    for name, share, temperature in ROUNDS:
        until = min(begun+share*(deadline-begun), deadline-reserve)
        if best is not None and until-time.monotonic() < reserve:
            continue
        before = time.monotonic()
        order = search.run(hotel, days, until, temperature=temperature)
        searched = time.monotonic()
        cleaned = search.drop_poor_value(*order[:2], deadline-reserve/2)
        candidate = time_order(p, *cleaned[:2], weights)
        status = cp_model.UNKNOWN
        if candidate is not None:
            solver = cp_model.CpSolver()
            solver.parameters.copy_from(parameters)
            solver.parameters.repair_hint = False
            callback.built = candidate
            if callback.set_phase_limit(solver, started, deadline):
                status = solver.solve(candidate.model, callback)
        reserve = max(reserve, 1.5*(time.monotonic()-searched))
        accepted = False
        if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            route = timed(candidate, solver)
            accepted = best is None or route.rank > best.rank
        rounds.append(dict(round=name, moves=order[3], swaps=cleaned[2], search_seconds=searched-before+(0 if rounds else trials),
                           timing_seconds=time.monotonic()-searched, accepted=accepted,
                           status=cp_model.CpSolver().status_name(status) if candidate is not None else "NO_ROUTE"))
        if accepted:
            best = route
            hotel, days = cleaned[:2]
        if best is None:
            break
    callback.built = built
    return best, rounds


def spending_ceiling(built, seconds, seed, *, hotels=None, visit_caps=None, repeats=False, capped=True):
    """Upper bound on expected cost under the hard cap with every meal and no repeated venue.

    `repeats` drops the last condition, for pools or budgets that cannot serve
    every meal at a different venue.
    `hotels` and `visit_caps` narrow the claim to trips that keep the lodging
    score and do not add stops. Without `capped` it bounds what the candidates offer.

    Clocks, routes and preferences are left out, so no itinerary with full meals
    and distinct venues can spend more than the returned amount.
    """
    p = built.input
    if legacy_transport_rate(p) is not None or budget_limit(p.budget) is None:
        return None
    if any(rule.is_hard and rule.minimum_count > 1 for rule in p.meal_requirements):
        return None  # The user may need one restaurant several times.
    model = cp_model.CpModel()
    allowed, hotels = hotels, {key: model.new_bool_var("") for key in built.hotel_vars}
    if hotels:
        model.add_exactly_one(hotels.values())
    if allowed is not None:
        model.add(sum(var for key, var in hotels.items() if key in allowed) == 1)
    expected = high = 0
    tickets, ticket_uses = pass_by_place(p), defaultdict(lambda: [[] for _ in built.nodes])
    venues = defaultdict(list)
    for index, (day, nodes) in enumerate(zip(p.time_constraints.days, built.nodes, strict=True)):
        left, right = day_bounds(day)
        slots = {slot.type: [] for slot in day.meal_windows}
        visits = []
        for node in nodes:
            if node.place_id in p.avoid_place_ids or not any(
                    min(right, close)-max(left, open_) >= node.duration for open_, close in node.windows):
                continue
            chosen = hotels[node.place_id] if node.kind in {"check_in", "check_out"} else model.new_bool_var("")
            if node.kind == "hotel_breakfast":
                model.add(chosen <= hotels[node.place_id])
            elif node.kind in {"visit", "meal"}:
                venues[(index, node.place_id) if repeats and node.kind == "meal" else node.place_id].append(chosen)
                if node.kind == "visit":
                    visits.append(chosen)
            if node.meal:
                slots[node.meal].append(chosen)
            if node.place_id in tickets:
                ticket_uses[tickets[node.place_id].product_key][index].append((chosen, node))
                continue
            expected += node.expected_twice*chosen
            high += node.cost_high*chosen
        if visit_caps is not None:
            model.add(sum(visits) <= visit_caps[index])
        for choices in slots.values():
            model.add_exactly_one(choices)
    for choices in venues.values():
        model.add_at_most_one(choices)
    for ticket in p.shared_passes:
        uses = ticket_uses[ticket.product_key]
        node = next((node for day in uses for _, node in day), None)
        if node:
            bought = sum(add_pass_purchases(model, ticket, [[chosen for chosen, _ in day] for day in uses]))
            expected += node.expected_twice*bought
            high += node.cost_high*bought
    if capped:
        model.add(high <= budget_limit(p.budget))
    model.maximize(expected)
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = seconds
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = seed
    status = solver.solve(model)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE, cp_model.UNKNOWN) or not 0 < solver.best_objective_bound < 1e18:
        return None
    return solver.best_objective_bound/2
