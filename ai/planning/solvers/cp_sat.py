"""One CP-SAT model for activities, meals, accommodation and both planning phases."""
from dataclasses import dataclass, field
import time

from ortools.sat.python import cp_model

from shared.contracts import PlanningInput, clock_minutes
from shared.planning_endpoints import VIRTUAL_IDS, day_endpoints
from ai.planning.constraints import (add_pass_purchases, budget_floor_twice, pass_by_place, budget_limit, cost_group, cost_in_scope, legacy_transport_rate, room_midpoints_twice,
                                     is_restaurant, meal_score, opening_windows, transport_mode_allowed)
from ai.planning.objectives import add_objective
from ai.planning.preflight import infeasibility_details
from shared.taxonomy import Taxonomy, matches_interest, planning_interest, planning_place_tags
from ai.planning.itinerary_edits import (
    fills_replacement, is_replaced, matches_visit, replacement_groups, requested_duration, start_bounds,
)
from ai.planning.meal_requirements import meal_matches, same_day_meal_limit, trip_meal_limit
from ai.planning.price_limits import price_target_matches, snapshot_limit_status
from ai.planning.utils.travel_matrix import edge_cost
from ai.planning.scheduling_policy import REST_ORIGINS, check_in_rest_target, day_bounds, road_policy


@dataclass
class Node:
    key: str
    place_id: str
    kind: str
    duration: int
    low: int
    high: int
    score: int
    types: list[str]
    windows: list[tuple[int, int]]
    meal: str | None = None
    budget_category: str | None = None
    present: object = None
    start: object = None
    earliest_arrival: object = None
    rest_deadline: object = None
    rest: object = 0
    expected_twice: int = 0  # Within the budget scope; zero for services it excludes.
    cost_high: int = 0


@dataclass
class BuiltModel:
    input: PlanningInput
    model: cp_model.CpModel = field(default_factory=cp_model.CpModel)
    nodes: list = field(default_factory=list)
    arcs: list = field(default_factory=list)
    edge_data: list = field(default_factory=list)
    hotel_vars: dict = field(default_factory=dict)
    dominated_hotels: set = field(default_factory=set)
    windows: list = field(default_factory=list)
    end_times: list = field(default_factory=list)
    day_counts: list = field(default_factory=list)
    day_visit_counts: list = field(default_factory=list)
    day_waiting: list = field(default_factory=list)
    day_rest: list = field(default_factory=list)
    check_in_rest: object = 0
    rest_allocations: list = field(default_factory=list)
    start_times: list = field(default_factory=list)
    day_busy: list = field(default_factory=list)
    active_days: list = field(default_factory=list)
    preference_misses: list = field(default_factory=list)
    constraint_details: list = field(default_factory=list)
    preflight_issues: list[str] | None = None
    coverage_requirements: list = field(default_factory=list)
    objective_components: dict = field(default_factory=dict)
    objective_info: dict = field(default_factory=dict)
    utility: object = 0
    utility_scale: int = 1
    meal_priority: object | None = None
    meal_priority_upper: int = 0
    flexible_cost_inputs: tuple | None = None
    score: object = 0
    travel: object = 0
    distance: object = 0
    long_legs: list = field(default_factory=list)
    cost_min: object = 0
    cost_max: object = 0
    cost_midpoint_twice: object = 0
    cost_upper_bound: int = 0
    assumptions: dict | None = None  # Requirement key to its literal in a conflict diagnosis.
    visit_matches: list = field(default_factory=list)
    # Per shared ticket: place IDs, purchase variable of each day, twice its midpoint.
    pass_purchases: list = field(default_factory=list)

    def require(self, constraint, key):
        """Attribute a hard constraint to the request that caused it."""
        if self.assumptions is not None:
            if key not in self.assumptions:
                self.assumptions[key] = self.model.new_bool_var(f"assume[{key}]")
            constraint.only_enforce_if(self.assumptions[key])

    def summary(self):
        names = [v.name for v in self.model.proto.variables]
        return dict(candidate_ids=[p.place_id for p in self.input.candidate_places],
            hotel_candidate_ids=list(self.hotel_vars), virtual_nodes=["START", "END"],
            days=len(self.nodes), variables=names,
            counts={prefix: sum(name.startswith(prefix+"[") for name in names)
                    for prefix in ("visit", "next", "start", "meal", "hotel")},
            total_variables=len(names), total_constraints=len(self.model.proto.constraints),
            budget_limit=budget_limit(self.input.budget), solver_config=self.input.solver_config.model_dump())


def dominated_hotels(p):
    """Hotels that cost more than another with identical modeled service and routes."""
    dominated = set()
    indices = {key: i for i, key in enumerate(p.travel_time_matrix.locations)}
    times = p.travel_time_matrix.values
    unavailable = set(p.avoid_place_ids) | {key for key, i in indices.items() if times[i][i] is None}
    if (len(p.hotel_candidates) < 2 or budget_floor_twice(p) is None
            or not cost_in_scope(p.budget, "accommodation")
            or p.required_place_groups or any(rule.is_hard for rule in [*p.price_limits, *p.meal_requirements])):
        return dominated
    named = {key for day in p.time_constraints.days for key in (day.start_location_id, day.end_location_id)}
    named.update(p.must_visit_place_ids)
    if p.baseline is not None:
        named.add(p.baseline.hotel_id)
    cheaper_by_service = {}
    for hotel in sorted(p.hotel_candidates, key=lambda item: (item.nightly_cost, item.place_id)):
        key = hotel.place_id
        if key in unavailable or key in named:
            continue
        index = indices[key]
        route = tuple((tuple(matrix.values[index]), tuple(row[index] for row in matrix.values))
                      for matrix in (p.travel_time_matrix, p.travel_distance_matrix))
        rate = hotel.room_rate
        signature = (hotel.score, hotel.check_in, hotel.check_in_until, hotel.check_out, hotel.check_out_from,
                     hotel.service_duration(p.hotel_service_minutes), hotel.breakfast_included,
                     hotel.breakfast_start, hotel.breakfast_end, hotel.breakfast_duration_minutes,
                     (rate.room_occupancies, rate.price_status, rate.confidence) if rate else None, route)
        for other in cheaper_by_service.setdefault(signature, []):
            low = rate.group_per_night.min if rate else hotel.nightly_cost
            other_low = other.room_rate.group_per_night.min if other.room_rate else other.nightly_cost
            if other.nightly_cost < hotel.nightly_cost and other_low <= low:
                dominated.add(key)
                break
        else:
            cheaper_by_service[signature].append(hotel)
    return dominated


def visit_match_literals(b, requirement, place_tags):
    """One exact indicator per activity that serves this requirement."""
    m, matches = b.model, []
    for day, nodes in zip(b.input.time_constraints.days, b.nodes):
        for node in nodes:
            if node.kind not in {"visit", "meal"} or not matches_visit(
                    requirement, day.day, node.place_id, place_tags.get(node.place_id, ())):
                continue
            low, high = start_bounds(requirement, node.duration)
            if low > high:
                continue
            if (low, high) == (0, 1439):
                matches.append(node.present)
                continue
            name = f"{requirement.requirement_id[:14]},{node.key},{day.day}"
            match, before, after = (m.new_bool_var(f"{prefix}[{name}]") for prefix in
                                    ("visit_match", "visit_before", "visit_after"))
            m.add(match <= node.present)
            m.add_linear_constraint(node.start, low, high).only_enforce_if(match)
            m.add(node.start < low).only_enforce_if(before)
            m.add(node.start > high).only_enforce_if(after)
            m.add_bool_or([node.present.Not(), before, after, match])
            matches.append(match)
    return matches


def add_edit_constraints(b, place_tags):
    """Enforce typed visit requirements and the protected parts of the accepted itinerary."""
    m, p = b.model, b.input
    for requirement in p.visit_requirements:
        matches = visit_match_literals(b, requirement, place_tags)
        b.visit_matches.append((requirement, matches))
        if requirement.is_hard:
            b.require(m.add(sum(matches) >= requirement.minimum_count), requirement.requirement_id)
            if requirement.place_reference is None:
                b.coverage_requirements.append((
                    "interest_provider_missing", f"{requirement.taxonomy or requirement.service_tag} visits",
                    requirement.minimum_count,
                    [[node.present] for day, items in zip(p.time_constraints.days, b.nodes) for node in items
                     if node.kind in {"visit", "meal"} and matches_visit(
                         requirement, day.day, node.place_id, place_tags.get(node.place_id, ()))]))
    baseline = p.baseline
    if baseline is None:
        return
    nodes = [(day.day, node) for day, items in zip(p.time_constraints.days, b.nodes) for node in items
             if node.kind in {"visit", "meal"}]
    kept = {}
    for item in baseline.activities:
        if item.keep is None:
            continue
        key = f"keep_day:{item.day}" if item.day in baseline.fixed_days else f"keep:{item.day}:{item.place_id}"
        kept[item.day, item.place_id, item.kind, item.meal_type] = key
        choices = [node for day, node in nodes
                   if (day, node.place_id, node.kind, node.meal) == (item.day, item.place_id, item.kind, item.meal_type)]
        b.require(m.add(sum(node.present for node in choices) == 1), key)
        if item.keep == "time":
            for node in choices:
                b.require(m.add(node.start == clock_minutes(item.start_time)), key)
    for day, node in nodes:
        slot = day, node.place_id, node.kind, node.meal
        if day in baseline.fixed_days and slot not in kept:
            b.require(m.add(node.present == 0), f"keep_day:{day}")
        if is_replaced(baseline, *slot):
            m.add(node.present == 0)
    if baseline.keep_hotel:
        choices = [b.hotel_vars[baseline.hotel_id]] if baseline.hotel_id in b.hotel_vars else []
        b.require(m.add(sum(choices) == 1), "keep_hotel")
    for item in baseline.replacements:
        if item.with_place_id is not None:
            choices = [node.present for day, node in nodes if day == item.day and node.place_id == item.with_place_id]
            b.require(m.add(sum(choices) >= 1), f"replace:{item.day}:{item.place_id}")
    for group, items in replacement_groups(baseline).items():
        choices = [node.present for day, node in nodes if fills_replacement(
            baseline, group, day, node.place_id, node.kind, node.meal, place_tags.get(node.place_id, ()))]
        b.coverage_requirements.append((
            "candidate_shortage", f"replacements on day {group[0]}", len(items), [[choice] for choice in choices]))
        for item in items:
            b.require(m.add(sum(choices) >= len(items)), f"replace:{item.day}:{item.place_id}")


def explain_conflict(planning_input, seconds):
    """Name the requests that cannot hold together. An empty list means no attributable conflict."""
    deadline = time.monotonic() + seconds
    # Most conflicts come from hours, fixed days or budget and need no route search.
    return (_find_conflict(planning_input, "schedule", deadline)
            or _find_conflict(planning_input, "full", deadline))


def _find_conflict(planning_input, mode, deadline):
    if time.monotonic() >= deadline:
        return []
    built = build_model(planning_input, diagnose=mode)
    if not built.assumptions:
        return []

    def conflict(keys):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        built.model.clear_assumptions()
        built.model.add_assumptions([built.assumptions[key] for key in keys])
        solver = cp_model.CpSolver()
        solver.parameters.max_time_in_seconds = remaining
        solver.parameters.num_search_workers = 1
        solver.parameters.cp_model_probing_level = 0
        solver.parameters.random_seed = planning_input.solver_config.random_seed
        if solver.solve(built.model) != cp_model.INFEASIBLE:
            return None
        core = set(solver.sufficient_assumptions_for_infeasibility())
        return [key for key in keys if built.assumptions[key].index in core]

    core = conflict(list(built.assumptions))
    # The first set is sufficient but can hold requests that play no part.
    for key in list(core or ()):
        if key in core and len(core) > 1:
            smaller = conflict([item for item in core if item != key])
            core = core if smaller is None else smaller
    return core or []


def build_model(planning_input, *, log_edges=False, pool=None, hotels=None, diagnose=None):
    """Build the trip model.

    `pool` (one set of node keys per day) and `hotels` build a smaller copy for
    a neighborhood of an input that already passed the full build. Objective
    denominators come from the input, so utilities stay on the same scale.
    `diagnose` leaves out the objective and guards each request with a literal. "schedule"
    also leaves out travel, "full" keeps it.
    """
    if pool is None:
        planning_input.check_execution_contract()
        p = PlanningInput.model_validate(planning_input.model_dump())
    else:
        p = planning_input
    transport_rate = legacy_transport_rate(p)
    b = BuiltModel(p, assumptions={} if diagnose else None)
    m = b.model
    ids = {pid: index for index, pid in enumerate(p.travel_time_matrix.locations)}
    times = p.travel_time_matrix.values
    distances = p.travel_distance_matrix.values
    road = road_policy(p.travel_distance_matrix.mode)
    unavailable = set(p.avoid_place_ids) | {pid for pid, i in ids.items() if times[i][i] is None}
    provenance = p.travel_distance_matrix.provenance
    distance_limit = provenance.daily_distance_limit_m if provenance is not None else None
    room_midpoints = room_midpoints_twice(p)
    if any(d.activity_window.start.value == d.activity_window.end.value for d in p.time_constraints.days):
        raise ValueError("Nonempty day windows are required")
    zones = {place.opening_hours.timezone for place in p.candidate_places}
    if len(zones) > 1:
        raise ValueError("This engine supports one local opening-hours timezone per trip")
    for day in p.time_constraints.days:
        if not transport_mode_allowed(day, p.travel_time_matrix.mode):
            raise ValueError("Travel matrix mode does not satisfy the hard transport mode")
        if len({meal.type for meal in day.meal_windows}) != len(day.meal_windows):
            raise ValueError("Duplicate meal windows are not supported")
    hotel_candidates = [h for h in p.hotel_candidates if hotels is None or h.place_id in hotels]
    for h in hotel_candidates:
        b.hotel_vars[h.place_id] = m.new_bool_var(f"hotel[{h.place_id}]")
    if b.hotel_vars:
        m.add_exactly_one(b.hotel_vars.values())
        if hotels is None:
            b.dominated_hotels = dominated_hotels(p)
            for key in b.dominated_hotels:
                m.add(b.hotel_vars[key] == 0)
    restaurants = {place.place_id for place in p.candidate_places if is_restaurant(place)}
    place_tags = {place.place_id: planning_place_tags(place) for place in p.candidate_places}
    required_ids = set(p.must_visit_place_ids)
    tickets = pass_by_place(p)
    selections = {place.place_id: [] for place in p.candidate_places
                  if place.place_id in required_ids or place.place_id in p.revisit_counts or place.place_id not in restaurants}
    score_terms, travel_terms, distance_terms, low_terms, high_terms, mid_terms = [], [], [], [], [], []
    trip_dining = {}

    for di, day in enumerate(p.time_constraints.days):
        left, right = clock_minutes(day.activity_window.start.value), clock_minutes(day.activity_window.end.value)
        b.windows.append((left, right))
        earliest, latest = day_bounds(day)
        if earliest >= latest:
            raise ValueError('Operational day window must be nonempty')
        b.constraint_details.append(f'Operational availability day {day.day}: [{earliest},{latest}]; preferred=[{left},{right}]; pace={day.pace.value}')
        nodes = []
        for place in p.candidate_places:
            windows = opening_windows(place.opening_hours, day.date, always_open=place.always_open)
            low, high = place.estimated_total_cost.min, place.estimated_total_cost.max
            if is_restaurant(place):
                for meal in day.meal_windows:
                    score = meal_score(place, meal.type)
                    if score is None:
                        continue
                    candidates = [(max(a, clock_minutes(meal.start)), min(z, clock_minutes(meal.end))) for a, z in windows]
                    duration = (max(place.visit_duration_typical, meal.duration_minutes)
                                if (p.meal_requirements or p.optimization.prefer_meals)
                                and requested_duration(p, place.place_id) is None else place.visit_duration_typical)
                    nodes.append(Node(f"{place.place_id}:{meal.type}", place.place_id, "meal", duration,
                        low, high, score, place.types, candidates, meal.type))
            else:
                nodes.append(Node(place.place_id, place.place_id, "visit", place.visit_duration_typical,
                                  low, high, place.score_places, place.types, windows,
                                  budget_category=place.budget_category))
        for hotel in hotel_candidates:
            if day.day == 1:
                total = hotel.nightly_cost*p.hotel_nights
                nodes.append(Node(f"{hotel.place_id}:check_in", hotel.place_id, "check_in", hotel.service_duration(p.hotel_service_minutes),
                    total, total, hotel.score, ["lodging"], [(clock_minutes(hotel.check_in),
                        min(latest, clock_minutes(hotel.check_in_until)) if hotel.check_in_until else latest)]))
            if day.day == p.hotel_nights+1:
                nodes.append(Node(f"{hotel.place_id}:check_out", hotel.place_id, "check_out", hotel.service_duration(p.hotel_service_minutes),
                    0, 0, 0, ["lodging"], [(max(earliest, clock_minutes(hotel.check_out_from))
                        if hotel.check_out_from else earliest, clock_minutes(hotel.check_out))]))
            if 2 <= day.day <= p.hotel_nights+1 and hotel.breakfast_included:
                for meal in day.meal_windows:
                    if meal.type == "breakfast":
                        nodes.append(Node(f"{hotel.place_id}:breakfast", hotel.place_id, "hotel_breakfast", hotel.breakfast_duration_minutes,
                            0, 0, 0, ["lodging"], [(max(clock_minutes(hotel.breakfast_start), clock_minutes(meal.start)),
                                                   min(clock_minutes(hotel.breakfast_end), clock_minutes(meal.end)))], "breakfast"))
        if pool is not None:
            nodes = [node for node in nodes if node.kind in {"check_in", "check_out"} or node.key in pool[di]]
        b.nodes.append(nodes)
        precedence_bounds = {}
        for index, node in enumerate(nodes, 2):
            prefix = "meal" if node.meal else "visit"
            node.present = m.new_bool_var(f"{prefix}[{node.key},{day.day}]")
            node.start = m.new_int_var(0, 1439, f"start[{node.key},{day.day}]")
            node.earliest_arrival = m.new_int_var(0, 1439, f"arrival[{node.key},{day.day}]")
            m.add(node.earliest_arrival == 0).only_enforce_if(node.present.Not())
            m.add(node.start == 0).only_enforce_if(node.present.Not())
            m.add(node.start >= node.earliest_arrival)
            if day.rest_minutes.value:
                node.rest = m.new_int_var(0, min(day.rest_minutes.value, 1439), f"rest[{node.key},{day.day}]")
                taking_rest = m.new_bool_var(f"taking_rest[{node.key},{day.day}]")
                m.add(taking_rest <= node.present)
                m.add(node.rest <= node.start-node.earliest_arrival)
                m.add(node.rest <= min(day.rest_minutes.value, 1439)*taking_rest)
                m.add(node.rest >= min(15, day.rest_minutes.value)*taking_rest)
            m.add(node.start >= earliest).only_enforce_if(node.present)
            m.add(node.start+node.duration <= latest).only_enforce_if(node.present)
            allowed, closes = [], []
            first_open, last_close = latest, earliest
            for wi, (a, z) in enumerate(node.windows):
                a, z = max(a, earliest), min(z, latest)
                if z-a < node.duration:
                    continue
                first_open, last_close = min(first_open, a), max(last_close, z)
                flag = m.new_bool_var(f"window[{node.key},{day.day},{wi}]")
                m.add(node.start >= a).only_enforce_if(flag)
                m.add(node.start+node.duration <= z).only_enforce_if(flag)
                allowed.append(flag)
                closes.append(z * flag)
            if node.kind == 'visit':
                # A selected visit with one available interval always closes
                # at this time. Avoid repeating its window literal on each arc.
                node.rest_deadline = last_close if len(allowed) == 1 else sum(closes)
            else:
                node.rest_deadline = latest
            m.add(sum(allowed) == node.present)
            if allowed and node.place_id not in unavailable:
                precedence_bounds[index] = (first_open, last_close)
            b.constraint_details.append(f"Opening/day windows {node.key} day {day.day}: {node.windows}; duration={node.duration}; day=[{earliest},{latest}]")
            if node.kind in {"visit", "meal"} and node.place_id in selections:
                selections[node.place_id].append(node.present)
            if node.place_id in unavailable:
                m.add(node.present == 0)
            if node.kind in {"check_in", "check_out"}:
                m.add(node.present == b.hotel_vars[node.place_id])
            if node.kind == "hotel_breakfast":
                m.add(node.present <= b.hotel_vars[node.place_id])
            score_terms.append(node.score*node.present)
            if cost_in_scope(p.budget, cost_group(node.kind, node.budget_category)):
                node.expected_twice, node.cost_high = node.low+node.high, node.high
                if node.place_id in tickets:
                    continue  # Charged through the ticket purchase below.
                low_terms.append(node.low*node.present)
                high_terms.append(node.high*node.present)
                expected_twice = room_midpoints.get(node.place_id, node.low+node.high) if node.kind == "check_in" else node.low+node.high
                node.expected_twice, node.cost_high = expected_twice, node.high
                mid_terms.append(expected_twice*node.present)
                b.cost_upper_bound += node.high
        dining_uses = {}
        for node in nodes:
            if node.kind == "meal":
                dining_uses.setdefault(node.place_id, []).append(node.present)
        for place_id, uses in dining_uses.items():
            trip_dining.setdefault(place_id, []).append(sum(uses))
            if len(uses) > 1:
                m.add(sum(uses) <= same_day_meal_limit(p.meal_requirements, day.day, place_id, len(p.time_constraints.days)))
        for meal in day.meal_windows:
            choices = [n.present for n in nodes if n.meal == meal.type]
            m.add(sum(choices) == 1 if meal.required else sum(choices) <= 1)
            b.constraint_details.append(f"Meal {meal.type} day {day.day}: {'exactly one' if meal.required else 'at most one'}; selected restaurants only")
        counts = day.target_activity_count
        count = sum(n.present for n in nodes if n.kind in {"visit", "meal", "hotel_breakfast"})
        b.day_counts.append(count)
        b.day_visit_counts.append(sum(n.present for n in nodes if n.kind == "visit"))
        if counts.min.is_hard:
            m.add(count >= counts.min.value)
        if counts.max.is_hard:
            m.add(count <= counts.max.value)
        if counts.target.is_hard:
            m.add(count == counts.target.value)
        preferences = []
        for pref in day.preferences:
            types = planning_interest(pref, p.interest_types)
            if pref.is_hard and not types:
                raise ValueError(f"Missing interest_types mapping: {pref.value}")
            choices = [n.present for n in nodes if matches_interest(place_tags.get(n.place_id, ()), types)]
            if Taxonomy.hotel in types and day.day <= p.hotel_nights + 1:
                choices.extend(b.hotel_vars.values())
            missing = m.new_bool_var(f"preference_missing[{pref.value},{day.day}]")
            m.add(sum(choices) == 0).only_enforce_if(missing)
            m.add(sum(choices) >= 1).only_enforce_if(missing.Not())
            if pref.is_hard:
                m.add(missing == 0)
                b.coverage_requirements.append(("interest_provider_missing", f"day {day.day} interest {pref.value}",
                                                1, [[choice] for choice in choices]))
            preferences.append((pref, missing))
        b.preference_misses.append(preferences)

        # Nodes 0 and 1 are mathematical start/end; only END -> START closes the circuit.
        numbered = {i+2: node for i, node in enumerate(nodes)}
        if diagnose == "schedule":
            # Drop travel but keep the visits apart. A conflict found here also holds with travel.
            m.add_no_overlap([m.new_optional_interval_var(
                node.start, node.duration, node.start + node.duration, node.present, f"visit_interval[{node.key},{day.day}]")
                for node in nodes])
            continue
        arcs, circuit, data = {}, [(1, 0, m.new_constant(1))], {}
        rest_allocations = {i: node.rest for i, node in numbered.items()}
        rest_origins = {i: [] for i in numbered} if day.rest_minutes.value else {}
        if day.day == 1 and check_in_rest_target(day) and any(n.kind == "check_in" for n in nodes):
            b.check_in_rest = m.new_int_var(0, day.rest_minutes.value, "check_in_rest")
        day_departure = m.new_int_var(earliest, latest, f"departure_time[{day.day}]")
        b.start_times.append(day_departure)
        end_time = m.new_int_var(earliest, latest, f"return_time[{day.day}]")
        b.end_times.append(end_time)
        departures = {i: node.start + node.duration for i, node in numbered.items()}
        departures[0] = day_departure
        start_id, end_id = day_endpoints(day, p.hotel_nights)
        start_is_hotel, end_is_hotel = start_id is None, end_id is None

        def transfer(origin, destination, i, j):
            a, z = ids[origin], ids[destination]
            t = times[a][z]
            if t is None:
                return None
            # These endpoint checks only use the earliest possible departure
            # and latest possible arrival, independently of any selected route.
            if i == 0:
                close = latest if j == 1 else precedence_bounds[j][1] - numbered[j].duration
                if earliest + t > close:
                    return None
            elif j == 1 and precedence_bounds[i][0] + numbered[i].duration + t > latest:
                return None
            return t, distances[a][z]

        for i in [0, *numbered]:
            for j in [1, *numbered]:
                if i == j:
                    continue
                source, target = numbered.get(i), numbered.get(j)
                reason = None
                if (source and i not in precedence_bounds) or (target and j not in precedence_bounds):
                    reason = "activity is unavailable on this day"
                elif source and target and source.meal and source.meal == target.meal:
                    reason = "at most one provider per meal"
                elif source and target and source.place_id in b.hotel_vars and target.place_id in b.hotel_vars and source.place_id != target.place_id:
                    reason = "only one hotel is selected"
                if source and target and reason is None:
                    travel_time = times[ids[source.place_id]][ids[target.place_id]]
                    if travel_time is None:
                        reason = "routing transfer is unavailable"
                    # For this necessary precedence check, only the earliest
                    # possible service start and the latest possible end matter.
                    elif precedence_bounds[i][0] + source.duration + travel_time + target.duration > precedence_bounds[j][1]:
                        reason = "no pair of opening/meal windows admits this precedence"
                if reason:
                    if log_edges:
                        b.constraint_details.append(f"Forbidden edge day {day.day}: {source.key if source else 'START'} -> {target.key if target else 'END'}: {reason}")
                    continue
                src = "START" if i == 0 else numbered[i].key
                dst = "END" if j == 1 else numbered[j].key
                from_id = start_id if i == 0 else numbered[i].place_id
                to_id = end_id if j == 1 else numbered[j].place_id
                dynamic = (i == 0 and start_is_hotel) or (j == 1 and end_is_hotel)
                if dynamic:
                    options = {
                        hotel_id: transfer(hotel_id if i == 0 and start_is_hotel else from_id,
                                           hotel_id if j == 1 and end_is_hotel else to_id, i, j)
                        for hotel_id in b.hotel_vars
                    }
                    possible = any(option is not None for option in options.values())
                else:
                    option = transfer(from_id, to_id, i, j)
                    possible = option is not None
                if not possible:
                    if log_edges:
                        b.constraint_details.append(f"Forbidden edge day {day.day}: {src} -> {dst}: transfer unavailable within day")
                    continue
                arc = m.new_bool_var(f"next[{src},{dst},{day.day}]")
                arcs[i, j] = arc
                circuit.append((i, j, arc))
                if dynamic:
                    tterms, dterms, cterms = [], [], []
                    max_cost = 0
                    for hotel_id, selected in b.hotel_vars.items():
                        option = options[hotel_id]
                        if option is None:
                            m.add(arc + selected <= 1)
                            continue
                        t, distance = option
                        conjunction = m.new_bool_var(f"hotel_edge[{hotel_id},{src},{dst},{day.day}]")
                        m.add(conjunction <= arc)
                        m.add(conjunction <= selected)
                        m.add(conjunction >= arc+selected-1)
                        cost = edge_cost(distance, transport_rate) or 0
                        max_cost = max(max_cost, cost)
                        tterms.append(t*conjunction)
                        dterms.append(distance*conjunction)
                        cterms.append(cost*conjunction)
                    time_expr, dist_expr, cost_expr = sum(tterms), sum(dterms), sum(cterms)
                else:
                    t, distance = option
                    cost = edge_cost(distance, transport_rate) or 0
                    time_expr, dist_expr, cost_expr = t*arc, distance*arc, cost*arc
                    if road and source and target and distance > road.leg_soft_meters:
                        b.long_legs.append((distance-road.leg_soft_meters)*arc)
                    max_cost = cost
                # Under the selected static arc the transfer time is already
                # fixed. Keep the literal out of the reified time equality.
                transit = time_expr if dynamic else t
                data[i, j] = (time_expr, dist_expr, cost_expr)
                travel_terms.append(time_expr)
                distance_terms.append(dist_expr)
                if transport_rate is not None:
                    low_terms.append(cost_expr)
                    high_terms.append(cost_expr)
                    mid_terms.append(2*cost_expr)
                    b.cost_upper_bound += max_cost
                departure = departures[i]
                if source and source.kind == "check_in" and day.rest_minutes.value:
                    m.add(b.check_in_rest == (target.rest if target else 0)).only_enforce_if(arc)
                if j == 1:
                    m.add(end_time == departure+transit).only_enforce_if(arc)
                else:
                    m.add(numbered[j].earliest_arrival == departure+transit).only_enforce_if(arc)
                    if i == 0:
                        m.add(numbered[j].start == numbered[j].earliest_arrival).only_enforce_if(arc)
                    elif rest_origins and source.kind in REST_ORIGINS:
                        rest_origins[j].append(arc)
                        # The destination's day bound already bounds the break
                        # when the origin is open until the end of the day.
                        if source.kind == 'visit' and (
                                not isinstance(source.rest_deadline, int) or source.rest_deadline < latest):
                            m.add(departure + target.rest <= source.rest_deadline).only_enforce_if(arc)
                if log_edges:
                    b.constraint_details.append(f"Travel precedence day {day.day} if {arc.name}: start({dst}) >= end({src}) + ({transit}); end({src})={departure}")
        for ni, node in numbered.items():
            circuit.append((ni, ni, node.present.Not()))
            if rest_origins:
                m.add(node.rest <= day.rest_minutes.value * cp_model.LinearExpr.sum(rest_origins[ni]))
            if node.kind == "check_out":
                for other in nodes:
                    if other.kind == "hotel_breakfast" and other.place_id == node.place_id:
                        m.add(node.start >= other.start+other.duration).only_enforce_if([node.present, other.present])
        m.add_circuit(circuit)
        if distance_limit is not None:
            m.add(sum(edge[1] for edge in data.values()) <= distance_limit)
        waiting = sum(node.start-node.earliest_arrival for node in nodes)
        b.day_waiting.append(waiting)
        rest = sum(rest_allocations.values())
        m.add(rest <= day.rest_minutes.value)
        active = m.new_bool_var(f"active_day[{day.day}]")
        m.add_max_equality(active, [0, *(node.present for node in nodes)])
        b.active_days.append(active)
        m.add(day_departure == earliest).only_enforce_if(active.Not())
        if day.rest_minutes.is_hard:
            m.add(rest >= day.rest_minutes.value * active)
        b.day_rest.append(rest)
        b.rest_allocations.append(rest_allocations)
        b.constraint_details.append(f'Rest day {day.day}: at an eligible origin before transfer; requested={day.rest_minutes.value}; hard={day.rest_minutes.is_hard}; no overnight default waiting')
        b.day_busy.append(sum(node.duration * node.present for node in nodes) + sum(edge[0] for edge in data.values()))
        # The selected path telescopes to this same identity. Expose it directly
        # so propagation accounts for the whole day without fixing any start hour.
        m.add(end_time == day_departure + b.day_busy[-1] + waiting)
        b.arcs.append(arcs)
        b.edge_data.append(data)
    for group in p.required_place_groups:
        distinct = []
        providers = []
        for pid in group.place_ids:
            visits = [node.present for nodes in b.nodes for node in nodes if node.place_id == pid]
            if visits:
                providers.append(visits)
                used = m.new_bool_var(f"feature[{group.constraint_id},{pid}]")
                m.add_max_equality(used, visits)
                distinct.append(used)
        m.add(sum(distinct) >= group.min_count)
        b.coverage_requirements.append(("feature_provider_missing", f"feature {group.constraint_id}",
                                        group.min_count, providers))
    for pref in p.time_constraints.required_interests:
        types = planning_interest(pref, p.interest_types)
        if not types:
            raise ValueError(f"Missing interest_types mapping: {pref.value}")
        choices = [n.present for day_nodes in b.nodes for n in day_nodes
                   if matches_interest(place_tags.get(n.place_id, ()), types)]
        if Taxonomy.hotel in types:
            choices.extend(b.hotel_vars.values())
        m.add(sum(choices) >= 1)
        b.coverage_requirements.append(("interest_provider_missing", f"trip interest {pref.value}",
                                        1, [[choice] for choice in choices]))
    for meal in p.meal_requirements:
        if not meal.is_hard:
            continue
        matching = [node for day, nodes in zip(p.time_constraints.days, b.nodes) for node in nodes
                    if meal_matches(meal, day.day, node.meal, node.place_id,
                                    place_tags.get(node.place_id, (Taxonomy.hotel,) if node.kind == "hotel_breakfast" else ()))]
        if meal.earliest_start is not None:
            for node in matching:
                m.add(node.start >= clock_minutes(meal.earliest_start)).only_enforce_if(node.present)
                if meal.latest_end is not None:
                    m.add(node.start+node.duration <= clock_minutes(meal.latest_end)).only_enforce_if(node.present)
        b.require(m.add(sum(node.present for node in matching) >= meal.minimum_count), meal.requirement_id)
        b.coverage_requirements.append(("meal_provider_missing", f"meal requirement {meal.requirement_id}",
                                        meal.minimum_count, [[node.present] for node in matching]))
    for cap in p.price_limits:
        if not cap.is_hard:
            continue
        choices = []
        providers = []
        targets = place_tags | {key: (Taxonomy.hotel,) for key in b.hotel_vars}
        for key, tags in targets.items():
            if not price_target_matches(cap, key, tags):
                continue
            selected = ([b.hotel_vars[key]] if key in b.hotel_vars else
                        [node.present for nodes in b.nodes for node in nodes
                         if node.place_id == key and node.kind in {"meal", "visit"}])
            if snapshot_limit_status(cap, p.price_snapshots.get(key)) != "MET":
                if cap.quantifier == "all" or cap.place_reference:
                    m.add(sum(selected) == 0)
            elif selected:
                providers.append(selected)
                used = m.new_bool_var(f"price_limit[{cap.id},{key}]")
                m.add_max_equality(used, selected)
                choices.append(used)
        if cap.quantifier == "at_least" or cap.place_reference:
            m.add(sum(choices) >= cap.minimum_count)
            b.coverage_requirements.append(("price_provider_missing", f"price limit {cap.id}",
                                            cap.minimum_count, providers))
    for place_id, uses in trip_dining.items():
        limit = trip_meal_limit(p, place_id)
        if limit is not None and len(uses) > 1:  # One day is limited above.
            m.add(sum(uses) <= limit)
    for pid, visits in selections.items():
        required = pid in required_ids or not p.optimization.allow_optional_places_to_be_skipped
        if pid in p.revisit_counts:
            b.require(m.add(sum(visits) == p.revisit_counts[pid]), f"must_visit:{pid}")
        elif pid in restaurants:
            b.require(m.add(sum(visits) >= 1), f"must_visit:{pid}")
            b.constraint_details.append(f"Mandatory meals at {pid}: at least one configured meal slot")
        else:
            choice = m.add(sum(visits) == 1 if required else sum(visits) <= 1)
            if required:
                b.require(choice, f"must_visit:{pid}")
            b.constraint_details.append(f"{'Mandatory' if required else 'Optional'} visits {pid}: sum(visit across days) {'=' if required else '<='} 1")
    add_edit_constraints(b, place_tags)
    for ticket in p.shared_passes:
        members = set(ticket.place_ids)
        covered = [[n for n in nodes if n.place_id in members] for nodes in b.nodes]
        charged = next((n for nodes in covered for n in nodes if n.cost_high), None)
        if charged is None:
            continue
        buys = add_pass_purchases(m, ticket, [[n.present for n in nodes] for nodes in covered])
        b.pass_purchases.append((members, buys, charged.expected_twice))
        low_terms.append(charged.low*sum(buys))
        high_terms.append(charged.high*sum(buys))
        mid_terms.append(charged.expected_twice*sum(buys))
        b.cost_upper_bound += charged.high*len(buys)
        b.constraint_details.append(
            f"Shared ticket {ticket.product_key}: charged once per {ticket.valid_days} day(s) for {len(members)} places")
    b.score, b.travel, b.distance = sum(score_terms), sum(travel_terms), sum(distance_terms)
    b.cost_min, b.cost_max, b.cost_midpoint_twice = sum(low_terms), sum(high_terms), sum(mid_terms)
    limit = budget_limit(p.budget)
    if limit is not None:
        b.require(m.add(b.cost_max <= limit), "budget")
    b.constraint_details.append(f"Hard budget: max cost <= {limit}; includes={p.budget.includes}; excludes={p.budget.excludes}")
    if diagnose:
        return b
    # On dense scenarios the native model remains authoritative. Avoid an
    # extra graph traversal on the critical path when it would be expensive.
    if pool is None and sum(len(edges) for edges in b.edge_data) <= 30_000:
        b.preflight_issues = infeasibility_details(b)
        if b.preflight_issues:
            m.add_bool_or([])
            b.constraint_details.extend(b.preflight_issues)
    add_objective(b)
    return b
