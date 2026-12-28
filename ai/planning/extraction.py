"""Extract selected CP-SAT arcs and times; never construct a replacement schedule."""
from shared.contracts import Activity, Itinerary, ItineraryDay
from shared.planning_endpoints import OPEN_ROUTE_WARNING, VIRTUAL_IDS, day_endpoints
from ai.planning.constraints import (
    activity_cost_status, budget_cost_categories, clock, cost_group, cost_in_scope, covered_by_pass,
    legacy_transport_rate, money_status, pass_by_place,
)
from ai.planning.scheduling_policy import day_bounds, visit_preferences
from ai.planning.routing_matrix import itinerary_routing_legs
from ai.planning.objectives import budget_diagnostics


def snapshot(built, value):
    p = built.input
    hotel = next((hid for hid, var in built.hotel_vars.items() if value(var)), None)
    days, routes, all_edges = [], [], []
    total_low, total_high, total_waiting, score_places = 0, 0, 0, 0
    visit_minutes, meal_minutes, service_minutes = 0, 0, 0
    day_metrics = []
    tickets, bought = pass_by_place(p), {}
    transport_priced = legacy_transport_rate(p) is not None
    breakdown = {g: dict(min=0, max=0) for g in ("activities", "food", "accommodation")}
    if transport_priced:
        breakdown["transport"] = dict(min=0, max=0)
    for di, day in enumerate(p.time_constraints.days):
        numbered = {index+2: node for index, node in enumerate(built.nodes[di])}
        successor = {i: j for (i, j), var in built.arcs[di].items() if value(var)}
        start_id, end_id = day_endpoints(day, p.hotel_nights, hotel)
        previous_end = value(built.start_times[di])
        time_blocks = []
        day_waiting = day_rest = 0
        low, high, transport = 0, 0, 0
        activities, route, edges = [], [start_id], []
        current = 0
        estimated_free_day = False
        seen = set()
        while current != 1:
            if current not in successor or current in seen:
                raise ValueError("Disconnected or cyclic extracted route")
            seen.add(current)
            following = successor[current]
            time_expr, _, cost_expr = built.edge_data[di][current, following]
            travel, cost = value(time_expr), value(cost_expr)
            transport += cost
            edges.append(["START" if current == 0 else numbered[current].key,
                          "END" if following == 1 else numbered[following].key])
            if following != 1:
                node = numbered[following]
                start = value(node.start)
                departure = start+node.duration
                open_start = current == 0 and start_id in VIRTUAL_IDS
                # Travel ends at the scheduled service. The CP gap is entirely
                # before the transfer, including any break at the previous stop.
                arrival = start
                if not open_start:
                    leave = start - travel
                    day_waiting += leave - previous_end
                    rest = value(built.rest_allocations[di].get(following, 0))
                    if rest:
                        time_blocks.append(dict(kind='rest', start_time=clock(previous_end), end_time=clock(previous_end+rest)))
                        day_rest += rest
                    if previous_end + rest < leave:
                        time_blocks.append(dict(kind='free_time', start_time=clock(previous_end+rest), end_time=clock(leave)))
                ticket = tickets.get(node.place_id)
                covered = covered_by_pass(ticket, di, bought)
                node_low, node_high = (0, 0) if covered else (node.low, node.high)
                price_status = activity_cost_status(p, node.place_id, node.kind, node_low, node_high)
                activities.append(Activity(place_id=node.place_id, types=node.types, arrival_time=clock(arrival),
                    start_time=clock(start), departure_time=clock(departure),
                    travel_minutes_from_previous=None if open_start else travel,
                    estimated_total_cost=dict(min=node_low, max=node_high), price_status=price_status,
                    kind=node.kind, meal_type=node.meal,
                    shared_pass_key=ticket.product_key if ticket else None))
                route.append(node.key)
                group = cost_group(node.kind, node.budget_category)
                breakdown[group]["min"] += node_low
                breakdown[group]["max"] += node_high
                if cost_in_scope(p.budget, group):
                    low += node_low
                    high += node_high
                    estimated_free_day |= price_status == "ESTIMATED_FREE"
                if node.kind == "visit":
                    visit_minutes += node.duration
                elif node.kind in {"meal", "hotel_breakfast"}:
                    meal_minutes += node.duration
                else:
                    service_minutes += node.duration
                if node.kind in {"visit", "meal"}:
                    score_places += node.score
                previous_end = departure
            else:
                open_return = end_id in VIRTUAL_IDS or (current == 0 and start_id in VIRTUAL_IDS)
                return_travel = None if open_return else travel
            current = following
        route.append(end_id)
        available_start, available_end = day_bounds(day)
        end_of_route = value(built.end_times[di])
        if end_of_route < available_end and (return_travel is not None or not activities):
            time_blocks.append(dict(kind='free_time', start_time=clock(end_of_route), end_time=None))
        target, maximum, busy_budget = visit_preferences(day, p.target_activities_per_day)
        day_metrics.append(dict(day=day.day, pace=day.pace.value, visit_target=target, preferred_visit_max=maximum,
            preferred_busy_minutes=busy_budget, visits=sum(a.kind == 'visit' for a in activities),
            busy_minutes=value(built.day_busy[di]), rest_minutes=day_rest, waiting_minutes=day_waiting,
            availability=[clock(available_start), clock(available_end)],
            departure_time=None if start_id in VIRTUAL_IDS else clock(value(built.start_times[di])),
            route_end=clock(end_of_route)))
        total_waiting += day_waiting
        if transport_priced:
            low += transport
            high += transport
            breakdown["transport"]["min"] += transport
            breakdown["transport"]["max"] += transport
        days.append(ItineraryDay(day=day.day, date=day.date, activities=activities,
            day_total_cost=dict(min=low, max=high), price_status=money_status(low, high, estimated_free=estimated_free_day),
            start_location_id=start_id, end_location_id=end_id,
            return_time=None if return_travel is None else clock(value(built.end_times[di])),
            return_travel_minutes=return_travel,
            departure_time=None if start_id in VIRTUAL_IDS else clock(value(built.start_times[di])),
            time_blocks=time_blocks))
        total_low += low
        total_high += high
        routes.append(route)
        all_edges.append(edges)
    components = {name: sum(value(expr)/denominator for expr, denominator in terms if denominator)
                  for name, terms in built.objective_components.items()}
    expected_cost, budget_components = budget_diagnostics(built, value)
    components.update(budget_components)
    utility = value(built.utility)/built.utility_scale
    metrics = dict(total_cost=dict(min=total_low, max=total_high), expected_cost=expected_cost,
        total_score_places=score_places,
        hotel_score=next((h.score for h in p.hotel_candidates if h.place_id == hotel), None),
        total_score_with_hotel=value(built.score), travel_minutes=value(built.travel), distance_m=value(built.distance),
        waiting_minutes=total_waiting, visit_minutes=visit_minutes, meal_minutes=meal_minutes,
        hotel_service_minutes=service_minutes, breakdown=breakdown, objective_components=components,
        utility=utility, hotel_id=hotel, hotel_nights=p.hotel_nights if hotel else 0,
        visited_ids=[a.place_id for day in days for a in day.activities if a.kind == "visit"],
        meals_scheduled=sum(a.kind in {"meal", "hotel_breakfast"} for day in days for a in day.activities),
        routes=routes, selected_edges=all_edges)
    metrics.update(rest_minutes=sum(d['rest_minutes'] for d in day_metrics), days=day_metrics)
    return days, metrics


def extract_itinerary(built, solver, native_status):
    from ai.planning.preflight import infeasibility_details

    p = built.input
    feasible = native_status in {"OPTIMAL", "FEASIBLE"}
    warnings = [OPEN_ROUTE_WARNING] if any(
        key in VIRTUAL_IDS for day in p.time_constraints.days for key in day_endpoints(day, p.hotel_nights)) else []
    if feasible:
        days, metrics = snapshot(built, solver.value)
        scheduled = {a.place_id for day in days for a in day.activities}
        total_cost = metrics["total_cost"]
        status = "feasible"
        message = f"Itinerary: {len(days)} days"
    else:
        days, metrics, scheduled, total_cost = [], None, set(), None
        status = "infeasible" if native_status == "INFEASIBLE" else "error"
        message = f"CP-SAT {native_status}: no itinerary extracted."
    reasons = {
        "INFEASIBLE": "solver_infeasible",
        "UNKNOWN": "solver_search_timeout",
        "MODEL_INVALID": "solver_model_invalid",
    }
    failures = [] if feasible else [f"{reasons[native_status]}: CP-SAT {native_status}"]
    if native_status == "INFEASIBLE":
        failures.extend(built.preflight_issues if built.preflight_issues is not None else infeasibility_details(built))
    routed = scheduled | {pid for d in days for pid in (d.start_location_id, d.end_location_id)}
    access = {key: point for key, point in p.road_access_points.items() if key in routed}
    itinerary = Itinerary(road_access_points=access, map_only_places=p.map_only_places,
        trip_id=p.trip_id, status=status, currency=p.budget.currency, days=days,
        budget_cost_categories=budget_cost_categories(p), price_snapshots=p.price_snapshots,
        routing_estimate=dict(mode=p.travel_distance_matrix.mode, provenance=p.travel_distance_matrix.provenance,
                              total_distance_m=metrics["distance_m"], legs=itinerary_routing_legs(p, days))
        if metrics and p.travel_distance_matrix.provenance is not None else None,
        summary=dict(total_scheduled_places=sum(len(d.activities) for d in days), total_cost=total_cost,
            price_status=money_status(total_cost["min"], total_cost["max"],
                estimated_free=any(day.price_status == "ESTIMATED_FREE" for day in days)) if total_cost else "UNKNOWN",
            total_travel_minutes=metrics["travel_minutes"] if metrics else 0,
            objective_value=metrics["utility"] if metrics else None, summary_message=message),
        dropped_places=[dict(place_id=place.place_id, reason="Not scheduled by CP-SAT; no internal explanation inferred")
                        for place in p.candidate_places if place.place_id not in scheduled] if feasible else [],
        relaxation_suggestions=[], diagnostics=dict(solver_status=status, optimality_proven=native_status == "OPTIMAL",
            unsatisfied_constraints=failures,
            warnings=warnings, native_solver_status=native_status),
        selected_hotel_id=metrics["hotel_id"] if metrics else None, hotel_nights=metrics["hotel_nights"] if metrics else 0)
    return itinerary, metrics
