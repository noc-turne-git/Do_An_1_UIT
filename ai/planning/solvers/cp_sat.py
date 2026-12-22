"""One CP-SAT model for activities, meals, accommodation and both planning phases."""
from dataclasses import dataclass, field

from ortools.sat.python import cp_model

from shared.contracts import PlanningInput, clock_minutes
from shared.planning_endpoints import VIRTUAL_IDS, day_endpoints
from ai.planning.constraints import (budget_limit, cost_group, cost_in_scope, legacy_transport_rate,
                                     is_restaurant, meal_score, opening_windows, transport_mode_allowed)
from ai.planning.objectives import add_objective
from shared.taxonomy import Taxonomy, matches_interest, planning_interest, planning_place_tags
from ai.planning.meal_requirements import meal_matches
from ai.planning.price_limits import price_target_matches, snapshot_limit_status
from ai.planning.utils.travel_matrix import edge_cost
from ai.planning.scheduling_policy import REST_ORIGINS, day_bounds, CAR_LEG_SOFT_METERS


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
    day_rest: list = field(default_factory=list)
    rest_allocations: list = field(default_factory=list)
    start_times: list = field(default_factory=list)
    day_busy: list = field(default_factory=list)
    active_days: list = field(default_factory=list)
    preference_misses: list = field(default_factory=list)
    constraint_details: list = field(default_factory=list)
    objective_components: dict = field(default_factory=dict)
    objective_info: dict = field(default_factory=dict)
    utility: object = 0
    utility_scale: int = 1
    score: object = 0
    travel: object = 0
    distance: object = 0
    long_legs: list = field(default_factory=list)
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


def build_model(planning_input):
    planning_input.check_execution_contract()
    p = PlanningInput.model_validate(planning_input.model_dump())
    transport_rate = legacy_transport_rate(p)
    b = BuiltModel(p)
    m = b.model
    ids = {pid: index for index, pid in enumerate(p.travel_time_matrix.locations)}
    provenance = p.travel_distance_matrix.provenance
    distance_limit = provenance.daily_distance_limit_m if provenance is not None else None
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
    for h in p.hotel_candidates:
        b.hotel_vars[h.place_id] = m.new_bool_var(f"hotel[{h.place_id}]")
    if b.hotel_vars:
        m.add_exactly_one(b.hotel_vars.values())
    restaurants = {place.place_id for place in p.candidate_places if is_restaurant(place)}
    place_tags = {place.place_id: planning_place_tags(place) for place in p.candidate_places}
    required_ids = set(p.must_visit_place_ids)
    selections = {place.place_id: [] for place in p.candidate_places
                  if place.place_id in required_ids or place.place_id not in restaurants}
    score_terms, travel_terms, distance_terms, low_terms, high_terms, mid_terms = [], [], [], [], [], []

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
                                if p.meal_requirements or p.optimization.prefer_meals else place.visit_duration_typical)
                    nodes.append(Node(f"{place.place_id}:{meal.type}", place.place_id, "meal", duration,
                        low, high, score, place.types, candidates, meal.type))
            else:
                nodes.append(Node(place.place_id, place.place_id, "visit", place.visit_duration_typical,
                                  low, high, place.score_places, place.types, windows,
                                  budget_category=place.budget_category))
        for hotel in p.hotel_candidates:
            if day.day == 1:
                total = hotel.nightly_cost*p.hotel_nights
                nodes.append(Node(f"{hotel.place_id}:check_in", hotel.place_id, "check_in", p.hotel_service_minutes,
                    total, total, hotel.score, ["lodging"], [(clock_minutes(hotel.check_in),
                        min(latest, clock_minutes(hotel.check_in_until)) if hotel.check_in_until else latest)]))
            if day.day == p.hotel_nights+1:
                nodes.append(Node(f"{hotel.place_id}:check_out", hotel.place_id, "check_out", p.hotel_service_minutes,
                    0, 0, 0, ["lodging"], [(max(earliest, clock_minutes(hotel.check_out_from))
                        if hotel.check_out_from else earliest, clock_minutes(hotel.check_out))]))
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
            for wi, (a, z) in enumerate(node.windows):
                a, z = max(a, earliest), min(z, latest)
                if z-a < node.duration:
                    continue
                flag = m.new_bool_var(f"window[{node.key},{day.day},{wi}]")
                m.add(node.start >= a).only_enforce_if(flag)
                m.add(node.start+node.duration <= z).only_enforce_if(flag)
                allowed.append(flag)
                closes.append(z * flag)
            node.rest_deadline = sum(closes) if node.kind == 'visit' else latest
            m.add(sum(allowed) == node.present)
            b.constraint_details.append(f"Opening/day windows {node.key} day {day.day}: {node.windows}; duration={node.duration}; day=[{earliest},{latest}]")
            if node.kind in {"visit", "meal"} and node.place_id in selections:
                selections[node.place_id].append(node.present)
            if node.place_id in p.avoid_place_ids:
                m.add(node.present == 0)
            if p.travel_time_matrix.values[ids[node.place_id]][ids[node.place_id]] is None:
                m.add(node.present == 0)
            if node.kind in {"check_in", "check_out"}:
                m.add(node.present == b.hotel_vars[node.place_id])
            if node.kind == "hotel_breakfast":
                m.add(node.present <= b.hotel_vars[node.place_id])
            score_terms.append(node.score*node.present)
            if cost_in_scope(p.budget, cost_group(node.kind, node.budget_category)):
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
            preferences.append((pref, missing))
        b.preference_misses.append(preferences)

        # Nodes 0 and 1 are mathematical start/end; only END -> START closes the circuit.
        numbered = {i+2: node for i, node in enumerate(nodes)}
        arcs, circuit, data = {}, [(1, 0, m.new_constant(1))], {}
        rest_allocations = {i: node.rest for i, node in numbered.items()}
        day_departure = m.new_int_var(earliest, latest, f"departure_time[{day.day}]")
        b.start_times.append(day_departure)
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
                if source and target and source.meal and source.meal == target.meal:
                    reason = "at most one provider per meal"
                elif source and target and source.place_id in b.hotel_vars and target.place_id in b.hotel_vars and source.place_id != target.place_id:
                    reason = "only one hotel is selected"
                if source and target and reason is None:
                    source_windows = [(max(a, earliest), min(z, latest)) for a, z in source.windows
                                      if min(z, latest)-max(a, earliest) >= source.duration]
                    target_windows = [(max(a, earliest), min(z, latest)) for a, z in target.windows
                                      if min(z, latest)-max(a, earliest) >= target.duration]
                    travel_time = values(source.place_id, target.place_id)[0]
                    if travel_time is None:
                        reason = "routing transfer is unavailable"
                    elif not any(a+source.duration+travel_time+target.duration <= z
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
                    max_cost = 0
                    for hotel_id, selected in b.hotel_vars.items():
                        actual_from = hotel_id if i == 0 and start_is_hotel else from_id
                        actual_to = hotel_id if j == 1 and end_is_hotel else to_id
                        t, distance = values(actual_from, actual_to)
                        if t is None:
                            m.add(arc + selected <= 1)
                            continue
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
                    t, distance = values(from_id, to_id)
                    if t is None:
                        m.add(arc == 0)
                        continue
                    cost = edge_cost(distance, transport_rate) or 0
                    time_expr, dist_expr, cost_expr = t*arc, distance*arc, cost*arc
                    if source and target and distance > CAR_LEG_SOFT_METERS:
                        b.long_legs.append((distance-CAR_LEG_SOFT_METERS)*arc)
                    max_cost = cost
                data[i, j] = (time_expr, dist_expr, cost_expr)
                travel_terms.append(time_expr)
                distance_terms.append(dist_expr)
                if transport_rate is not None:
                    low_terms.append(cost_expr)
                    high_terms.append(cost_expr)
                    mid_terms.append(2*cost_expr)
                    b.cost_upper_bound += max_cost
                departure = day_departure if i == 0 else numbered[i].start+numbered[i].duration
                if j == 1:
                    m.add(end_time == departure+time_expr).only_enforce_if(arc)
                else:
                    m.add(numbered[j].earliest_arrival == departure+time_expr).only_enforce_if(arc)
                    if i == 0:
                        m.add(numbered[j].start == numbered[j].earliest_arrival).only_enforce_if(arc)
                    elif day.rest_minutes.value:
                        # A break is taken after service at the origin, before travelling.
                        if source.kind not in REST_ORIGINS:
                            m.add(target.rest == 0).only_enforce_if(arc)
                        elif source.kind == 'visit':
                            m.add(departure + target.rest <= source.rest_deadline).only_enforce_if(arc)
                b.constraint_details.append(f"Travel precedence day {day.day} if {arc.name}: start({dst}) >= end({src}) + ({time_expr}); end({src})={departure}")
        for ni, node in numbered.items():
            circuit.append((ni, ni, node.present.Not()))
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
        for pid in group.place_ids:
            visits = [node.present for nodes in b.nodes for node in nodes if node.place_id == pid]
            if visits:
                used = m.new_bool_var(f"feature[{group.constraint_id},{pid}]")
                m.add_max_equality(used, visits)
                distinct.append(used)
        m.add(sum(distinct) >= group.min_count)
    for pref in p.time_constraints.required_interests:
        types = planning_interest(pref, p.interest_types)
        if not types:
            raise ValueError(f"Missing interest_types mapping: {pref.value}")
        choices = [n.present for day_nodes in b.nodes for n in day_nodes
                   if matches_interest(place_tags.get(n.place_id, ()), types)]
        if Taxonomy.hotel in types:
            choices.extend(b.hotel_vars.values())
        m.add(sum(choices) >= 1)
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
        m.add(sum(node.present for node in matching) >= meal.minimum_count)
    for cap in p.price_limits:
        if not cap.is_hard:
            continue
        choices = []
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
                used = m.new_bool_var(f"price_limit[{cap.id},{key}]")
                m.add_max_equality(used, selected)
                choices.append(used)
        if cap.quantifier == "at_least" or cap.place_reference:
            m.add(sum(choices) >= cap.minimum_count)
    for pid, visits in selections.items():
        required = pid in required_ids or not p.optimization.allow_optional_places_to_be_skipped
        if pid in restaurants:
            m.add(sum(visits) >= 1)
            b.constraint_details.append(f"Mandatory meals at {pid}: at least one configured meal slot")
        else:
            m.add(sum(visits) == 1 if required else sum(visits) <= 1)
            b.constraint_details.append(f"{'Mandatory' if required else 'Optional'} visits {pid}: sum(visit across days) {'=' if required else '<='} 1")
    b.score, b.travel, b.distance = sum(score_terms), sum(travel_terms), sum(distance_terms)
    b.cost_min, b.cost_max, b.cost_midpoint_twice = sum(low_terms), sum(high_terms), sum(mid_terms)
    limit = budget_limit(p.budget)
    if limit is not None:
        m.add(b.cost_max <= limit)
    b.constraint_details.append(f"Hard budget: max cost <= {limit}; includes={p.budget.includes}; excludes={p.budget.excludes}")
    add_objective(b)
    return b
