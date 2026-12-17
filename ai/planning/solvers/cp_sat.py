"""One CP-SAT model for activities, meals, accommodation and both planning phases."""
from dataclasses import dataclass, field
from unicodedata import normalize

from ortools.sat.python import cp_model

from shared.contracts import PlanningInput, clock_minutes
from shared.planning_endpoints import day_endpoints
from ai.planning.constraints import (budget_limit, cost_group, cost_in_scope,
                                     is_restaurant, opening_windows)
from ai.planning.objectives import add_objective
from ai.planning.utils.travel_matrix import edge_cost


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
    present: object = None
    start: object = None


@dataclass
class BuiltModel:
    input: PlanningInput
    model: cp_model.CpModel = field(default_factory=cp_model.CpModel)
    nodes: list = field(default_factory=list)
    arcs: list = field(default_factory=list)
    edge_data: list = field(default_factory=list)
    hotel_vars: dict = field(default_factory=dict)
    windows: list = field(default_factory=list)
    end_times: list = field(default_factory=list)
    day_counts: list = field(default_factory=list)
    day_visit_counts: list = field(default_factory=list)
    day_waiting: list = field(default_factory=list)
    preference_misses: list = field(default_factory=list)
    constraint_details: list = field(default_factory=list)
    objective_components: dict = field(default_factory=dict)
    objective_info: dict = field(default_factory=dict)
    utility: object = 0
    utility_scale: int = 1
    score: object = 0
    travel: object = 0
    distance: object = 0
    cost_min: object = 0
    cost_max: object = 0
    cost_midpoint_twice: object = 0
    cost_upper_bound: int = 0

    def summary(self):
        names = [v.name for v in self.model.proto.variables]
        return dict(candidate_ids=[p.place_id for p in self.input.candidate_places],
            hotel_candidate_ids=list(self.hotel_vars), virtual_nodes=["START", "END"],
            days=len(self.nodes), variables=names,
            counts={prefix: sum(name.startswith(prefix+"[") for name in names)
                    for prefix in ("visit", "next", "start", "meal", "hotel")},
            total_variables=len(names), total_constraints=len(self.model.proto.constraints),
            budget_limit=budget_limit(self.input.budget), solver_config=self.input.solver_config.model_dump())


def _canonical_transport_mode(value: str) -> str:
    mode = " ".join(normalize("NFC", value).casefold().split())
    return "motorbike" if mode in {"xe máy", "xe may"} else mode


def build_model(planning_input):
    p = PlanningInput.model_validate(planning_input.model_dump())
    b = BuiltModel(p)
    m = b.model
    ids = {pid: index for index, pid in enumerate(p.travel_time_matrix.locations)}
    if any(d.activity_window.start.value == d.activity_window.end.value for d in p.time_constraints.days):
        raise ValueError("Nonempty day windows are required")
    zones = {place.opening_hours.timezone for place in p.candidate_places}
    if len(zones) > 1:
        raise ValueError("This engine supports one local opening-hours timezone per trip")
    matrix_mode = _canonical_transport_mode(p.travel_time_matrix.mode)
    for day in p.time_constraints.days:
        if day.transport_mode.is_hard and matrix_mode not in map(_canonical_transport_mode, day.transport_mode.value):
            raise ValueError("Travel matrix mode does not satisfy the hard transport mode")
        if len({meal.type for meal in day.meal_windows}) != len(day.meal_windows):
            raise ValueError("Duplicate meal windows are not supported")
    for h in p.hotel_candidates:
        b.hotel_vars[h.place_id] = m.new_bool_var(f"hotel[{h.place_id}]")
    if b.hotel_vars:
        m.add_exactly_one(b.hotel_vars.values())
    selections = {place.place_id: [] for place in p.candidate_places if not is_restaurant(place)}
    score_terms, travel_terms, distance_terms, low_terms, high_terms, mid_terms = [], [], [], [], [], []

    for di, day in enumerate(p.time_constraints.days):
        left, right = clock_minutes(day.activity_window.start.value), clock_minutes(day.activity_window.end.value)
        b.windows.append((left, right))
        earliest = left if day.activity_window.start.is_hard else 0
        latest = right if day.activity_window.end.is_hard else 1439
        nodes = []
        for place in p.candidate_places:
            windows = opening_windows(place.opening_hours, day.date)
            low, high = place.estimated_total_cost.min, place.estimated_total_cost.max
            if is_restaurant(place):
                for meal in day.meal_windows:
                    candidates = [(max(a, clock_minutes(meal.start)), min(z, clock_minutes(meal.end))) for a, z in windows]
                    nodes.append(Node(f"{place.place_id}:{meal.type}", place.place_id, "meal", place.visit_duration_typical,
                        low, high, place.score_places, place.types, candidates, meal.type))
            else:
                nodes.append(Node(place.place_id, place.place_id, "visit", place.visit_duration_typical,
                                  low, high, place.score_places, place.types, windows))
        for hotel in p.hotel_candidates:
            if day.day == 1:
                total = hotel.nightly_cost*p.hotel_nights
                nodes.append(Node(f"{hotel.place_id}:check_in", hotel.place_id, "check_in", p.hotel_service_minutes,
                    total, total, hotel.score, ["lodging"], [(clock_minutes(hotel.check_in), latest)]))
            if day.day == p.hotel_nights+1:
                nodes.append(Node(f"{hotel.place_id}:check_out", hotel.place_id, "check_out", p.hotel_service_minutes,
                    0, 0, 0, ["lodging"], [(earliest, clock_minutes(hotel.check_out))]))
            if 2 <= day.day <= p.hotel_nights+1 and hotel.breakfast_included:
                for meal in day.meal_windows:
                    if meal.type == "breakfast":
                        nodes.append(Node(f"{hotel.place_id}:breakfast", hotel.place_id, "hotel_breakfast", hotel.breakfast_duration_minutes,
                            0, 0, 0, ["lodging"], [(max(clock_minutes(hotel.breakfast_start), clock_minutes(meal.start)),
                                                   min(clock_minutes(hotel.breakfast_end), clock_minutes(meal.end)))], "breakfast"))
        b.nodes.append(nodes)
        for node in nodes:
            prefix = "meal" if node.meal else "visit"
            node.present = m.new_bool_var(f"{prefix}[{node.key},{day.day}]")
            node.start = m.new_int_var(0, 1439, f"start[{node.key},{day.day}]")
            m.add(node.start == 0).only_enforce_if(node.present.Not())
            m.add(node.start >= earliest).only_enforce_if(node.present)
            m.add(node.start+node.duration <= latest).only_enforce_if(node.present)
            allowed = []
            for wi, (a, z) in enumerate(node.windows):
                a, z = max(a, earliest), min(z, latest)
                if z-a < node.duration:
                    continue
                flag = m.new_bool_var(f"window[{node.key},{day.day},{wi}]")
                m.add(node.start >= a).only_enforce_if(flag)
                m.add(node.start+node.duration <= z).only_enforce_if(flag)
                allowed.append(flag)
            m.add(sum(allowed) == node.present)
            b.constraint_details.append(f"Opening/day windows {node.key} day {day.day}: {node.windows}; duration={node.duration}; day=[{earliest},{latest}]")
            if node.kind == "visit":
                selections[node.place_id].append(node.present)
            if node.place_id in p.avoid_place_ids:
                m.add(node.present == 0)
            if node.kind in {"check_in", "check_out"}:
                m.add(node.present == b.hotel_vars[node.place_id])
            if node.kind == "hotel_breakfast":
                m.add(node.present <= b.hotel_vars[node.place_id])
            score_terms.append(node.score*node.present)
            if cost_in_scope(p.budget, cost_group(node.kind)):
                low_terms.append(node.low*node.present)
                high_terms.append(node.high*node.present)
                mid_terms.append((node.low+node.high)*node.present)
                b.cost_upper_bound += node.high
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
        preferences = []
        for pref in day.preferences:
            if pref.value not in p.interest_types:
                raise ValueError(f"Missing interest_types mapping: {pref.value}")
            choices = [n.present for n in nodes if set(n.types) & set(p.interest_types[pref.value])]
            missing = m.new_bool_var(f"preference_missing[{pref.value},{day.day}]")
            m.add(sum(choices) == 0).only_enforce_if(missing)
            m.add(sum(choices) >= 1).only_enforce_if(missing.Not())
            if pref.is_hard:
                m.add(missing == 0)
            preferences.append((pref, missing))
        b.preference_misses.append(preferences)

        # Nodes 0 and 1 are mathematical start/end; only END -> START closes the circuit.
        numbered = {i+2: node for i, node in enumerate(nodes)}
        arcs, circuit, data, gaps = {}, [(1, 0, m.new_constant(1))], {}, []
        end_time = m.new_int_var(earliest, latest, f"return_time[{day.day}]")
        b.end_times.append(end_time)
        start_id, end_id = day_endpoints(day, p.hotel_nights)
        start_is_hotel, end_is_hotel = start_id is None, end_id is None

        def values(origin, destination):
            return (p.travel_time_matrix.values[ids[origin]][ids[destination]],
                    p.travel_distance_matrix.values[ids[origin]][ids[destination]])

        for i in [0, *numbered]:
            for j in [1, *numbered]:
                if i == j:
                    continue
                source, target = numbered.get(i), numbered.get(j)
                reason = None
                if source and source.kind == "check_in" and j != 1:
                    reason = "check-in must be last"
                elif j == 1 and day.day == 1 and b.hotel_vars and (not source or source.kind != "check_in"):
                    reason = "arrival route must finish with check-in"
                elif target and target.kind == "check_out" and source and source.kind in {"visit", "meal"}:
                    reason = "checkout precedes outside activities"
                elif source and target and source.meal and source.meal == target.meal:
                    reason = "at most one provider per meal"
                elif source and target and source.place_id in b.hotel_vars and target.place_id in b.hotel_vars and source.place_id != target.place_id:
                    reason = "only one hotel is selected"
                if source and target and reason is None:
                    source_windows = [(max(a, earliest), min(z, latest)) for a, z in source.windows
                                      if min(z, latest)-max(a, earliest) >= source.duration]
                    target_windows = [(max(a, earliest), min(z, latest)) for a, z in target.windows
                                      if min(z, latest)-max(a, earliest) >= target.duration]
                    travel_time = values(source.place_id, target.place_id)[0]
                    if not any(a+source.duration+travel_time+target.duration <= z
                               for a, _ in source_windows for _, z in target_windows):
                        reason = "no pair of opening/meal windows admits this precedence"
                if reason:
                    b.constraint_details.append(f"Forbidden edge day {day.day}: {source.key if source else 'START'} -> {target.key if target else 'END'}: {reason}")
                    continue
                src = "START" if i == 0 else numbered[i].key
                dst = "END" if j == 1 else numbered[j].key
                arc = m.new_bool_var(f"next[{src},{dst},{day.day}]")
                arcs[i, j] = arc
                circuit.append((i, j, arc))
                from_id = start_id if i == 0 else numbered[i].place_id
                to_id = end_id if j == 1 else numbered[j].place_id
                dynamic = (i == 0 and start_is_hotel) or (j == 1 and end_is_hotel)
                if dynamic:
                    tterms, dterms, cterms = [], [], []
                    for hotel_id, selected in b.hotel_vars.items():
                        conjunction = m.new_bool_var(f"hotel_edge[{hotel_id},{src},{dst},{day.day}]")
                        m.add(conjunction <= arc)
                        m.add(conjunction <= selected)
                        m.add(conjunction >= arc+selected-1)
                        actual_from = hotel_id if i == 0 and start_is_hotel else from_id
                        actual_to = hotel_id if j == 1 and end_is_hotel else to_id
                        t, distance = values(actual_from, actual_to)
                        cost = edge_cost(distance, p.travel_cost_per_km)
                        tterms.append(t*conjunction)
                        dterms.append(distance*conjunction)
                        cterms.append(cost*conjunction)
                    time_expr, dist_expr, cost_expr = sum(tterms), sum(dterms), sum(cterms)
                    max_cost = max(edge_cost(values(hid if i == 0 and start_is_hotel else from_id,
                        hid if j == 1 and end_is_hotel else to_id)[1], p.travel_cost_per_km) for hid in b.hotel_vars)
                else:
                    t, distance = values(from_id, to_id)
                    cost = edge_cost(distance, p.travel_cost_per_km)
                    time_expr, dist_expr, cost_expr = t*arc, distance*arc, cost*arc
                    max_cost = cost
                data[i, j] = (time_expr, dist_expr, cost_expr)
                travel_terms.append(time_expr)
                distance_terms.append(dist_expr)
                if cost_in_scope(p.budget, "transport"):
                    low_terms.append(cost_expr)
                    high_terms.append(cost_expr)
                    mid_terms.append(2*cost_expr)
                    b.cost_upper_bound += max_cost
                departure = earliest if i == 0 else numbered[i].start+numbered[i].duration
                if j == 1:
                    m.add(end_time == departure+time_expr).only_enforce_if(arc)
                else:
                    m.add(numbered[j].start >= departure+time_expr).only_enforce_if(arc)
                    if i != 0:
                        gap = m.new_int_var(0, 1439, f"waiting[{src},{dst},{day.day}]")
                        m.add(gap == numbered[j].start-departure-time_expr).only_enforce_if(arc)
                        m.add(gap == 0).only_enforce_if(arc.Not())
                        gaps.append(gap)
                b.constraint_details.append(f"Travel precedence day {day.day} if {arc.name}: start({dst}) >= end({src}) + ({time_expr}); end({src})={departure}")
        for ni, node in numbered.items():
            circuit.append((ni, ni, node.present.Not()))
            if node.kind == "check_in":
                # Check-in is the final scheduled activity on arrival day.
                m.add(arcs[ni, 1] == node.present)
            if node.kind == "check_out":
                for other in nodes:
                    if other.kind in {"visit", "meal"}:
                        m.add(other.start >= node.start+node.duration).only_enforce_if([node.present, other.present])
                    elif other.kind == "hotel_breakfast" and other.place_id == node.place_id:
                        m.add(node.start >= other.start+other.duration).only_enforce_if([node.present, other.present])
        m.add_circuit(circuit)
        waiting = sum(gaps)
        b.day_waiting.append(waiting)
        if day.rest_minutes.is_hard:
            m.add(waiting >= day.rest_minutes.value)
        b.arcs.append(arcs)
        b.edge_data.append(data)
    for pid, visits in selections.items():
        required = pid in p.must_visit_place_ids or not p.optimization.allow_optional_places_to_be_skipped
        m.add(sum(visits) == 1 if required else sum(visits) <= 1)
        b.constraint_details.append(f"{'Mandatory' if required else 'Optional'} visits {pid}: sum(visit across days) {'=' if required else '<='} 1")
    for pid in p.must_visit_place_ids:
        if pid not in selections:
            raise ValueError("Mandatory restaurant visits need explicit meal constraints")
    b.score, b.travel, b.distance = sum(score_terms), sum(travel_terms), sum(distance_terms)
    b.cost_min, b.cost_max, b.cost_midpoint_twice = sum(low_terms), sum(high_terms), sum(mid_terms)
    limit = budget_limit(p.budget)
    if limit is not None:
        m.add(b.cost_max <= limit)
    b.constraint_details.append(f"Hard budget: max cost <= {limit}; includes={p.budget.includes}; excludes={p.budget.excludes}")
    add_objective(b)
    return b
