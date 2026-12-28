from pathlib import Path

import pytest
from ortools.sat.python import cp_model

from ai.planning import engine as engine_module
from ai.planning.engine import CPSATPlanningEngine
from ai.planning.extraction import extract_itinerary
from ai.planning.neighborhoods import (
    search_routes, seed_full_model, service_rank, spending_ceiling, time_order, timed as timed_route,
)
from ai.planning.objectives import EARLY_BUDGET_WEIGHT, search_value
from ai.planning.scheduling_policy import ROAD_POLICIES, road_policy
from ai.planning.solvers.alns import RouteSearch
from ai.planning.solvers.cp_sat import build_model
from ai.planning.validator import ItineraryValidator
from shared.contracts import PlanningInput
from shared.transport import TransportMode


@pytest.fixture
def trip():
    return PlanningInput.model_validate_json(
        (Path(__file__).parent/'fixtures/planning_quality.json').read_text(encoding='utf-8'))


def parameters():
    values = cp_model.CpSolver().parameters
    values.num_search_workers = 2
    values.random_seed = 42
    return values


def routed(p, seconds=2.5):
    import time
    built = build_model(p)
    now = time.monotonic()
    callback = engine_module.SolutionRecorder(built, None, None)
    return search_routes(built, parameters(), now, now+seconds, callback)


def as_motorbike(p):
    for matrix in (p.travel_time_matrix, p.travel_distance_matrix):
        matrix.mode = 'motorbike'
        matrix.provenance = None
    for day in p.time_constraints.days:
        day.transport_mode.value = ['motorbike']
    return p


def test_route_search_result_passes_the_independent_validator(trip):
    best, rounds = routed(trip)
    assert rounds[0]['accepted']
    plan, metrics = extract_itinerary(best.built, best.solver, 'FEASIBLE')
    assert ItineraryValidator().check(plan, trip, metrics=metrics).validation.is_valid


def test_compact_model_keeps_the_utility_of_the_full_model(trip):
    built = build_model(trip)
    search = RouteSearch(built)
    hotel = next(iter(search.hotels))
    days = search.construct(hotel)
    compact = time_order(trip, hotel, days, None)
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = 10
    assert solver.solve(compact.model) == cp_model.OPTIMAL
    full = built.model.clone()
    for key, var in built.hotel_vars.items():
        full.add(var == (key == hotel))
    for keys, nodes, small in zip(days, built.nodes, compact.nodes, strict=True):
        by_key = {node.key: node for node in small}
        for node in nodes:
            full.add(node.present == (node.key in keys))
            if node.key in keys:
                full.add(node.start == solver.value(by_key[node.key].start))
                full.add(node.rest == solver.value(by_key[node.key].rest))
    full.maximize(built.utility)
    check = cp_model.CpSolver()
    check.parameters.max_time_in_seconds = 10
    assert check.solve(full) == cp_model.OPTIMAL
    assert check.value(built.utility)/built.utility_scale == pytest.approx(
        solver.value(compact.utility)/compact.utility_scale, abs=1e-9)


def test_route_search_keeps_a_remote_must_visit(trip):
    p = as_motorbike(trip)
    remote = next(place for place in p.candidate_places if place.place_id == 'park')
    p.must_visit_place_ids = [remote.place_id]
    index = p.travel_distance_matrix.locations.index(remote.place_id)
    for j in range(len(p.travel_distance_matrix.locations)):
        if j != index:
            p.travel_distance_matrix.values[index][j] = p.travel_distance_matrix.values[j][index] = 25_000
            p.travel_time_matrix.values[index][j] = p.travel_time_matrix.values[j][index] = 50
    best, _ = routed(p)
    _, metrics = extract_itinerary(best.built, best.solver, 'FEASIBLE')
    assert remote.place_id in metrics['visited_ids']


def test_motorbike_road_cost_is_soft_and_matches_the_validator(trip):
    p = as_motorbike(trip)
    p.solver_config.time_limit_seconds = 3
    result = CPSATPlanningEngine().solve(p)
    assert result.metrics['objective_components']['D_road'] > 0
    assert ItineraryValidator().check(result.itinerary, p, metrics=result.metrics).validation.is_valid
    assert road_policy('walking') is None
    assert ROAD_POLICIES[TransportMode.CAR].daily_soft_meters == 15_000


def test_spending_has_one_fixed_price_and_stops_paying_at_the_floor(trip):
    trip.optimization.budget_profile = 'utilization'
    built = build_model(trip)
    search = RouteSearch(built)
    hotel = next(iter(search.hotels))
    days = search.construct(hotel)
    meal = next(key.rsplit(':', 1)[0] for keys in days for key in keys if key.endswith(':lunch'))

    def timed(p):
        candidate = time_order(p, hotel, days, build_model(p).flexible_cost_inputs[1])
        solver = cp_model.CpSolver()
        solver.parameters.max_time_in_seconds = 10
        assert solver.solve(candidate.model) in (cp_model.OPTIMAL, cp_model.FEASIBLE)
        return timed_route(candidate, solver)

    dearer = trip.model_copy(deep=True)
    cost = next(place for place in dearer.candidate_places if place.place_id == meal).estimated_total_cost
    cost.min, cost.max = cost.min+20_000, cost.max+20_000
    dearer.price_snapshots.pop(meal, None)
    before, after = timed(trip), timed(dearer)
    amount = trip.budget.amount
    share = [route.solver.value(route.built.cost_midpoint_twice)/(2*amount) for route in (before, after)]
    gained = float(EARLY_BUDGET_WEIGHT)*(min(share[1], .9)-min(share[0], .9))
    assert after.rank[1]-before.rank[1] == pytest.approx(gained, abs=1e-6)

    # Above the floor the same price increase is worth nothing.
    for p in (trip, dearer):
        p.budget.amount = int(share[0]*amount/.95)
        p.budget.flexibility, p.budget.max_overrun_percent = 'flexible', 50
    rich, richer = timed(trip), timed(dearer)
    quality = [search_value(route.built, route.solver.value) for route in (rich, richer)]
    assert quality[1] <= quality[0]+1e-9


def test_one_missing_meal_costs_more_than_repeating_restaurants(trip):
    search = RouteSearch(build_model(trip))
    hotel = next(iter(search.hotels))
    days = search.construct(hotel)
    per_day = [[key for key in keys if search.nodes[di][key].kind == 'meal'] for di, keys in enumerate(days)]
    di, key = next((di, keys[0]) for di, keys in enumerate(per_day) if keys)
    missing = (*days[:di], tuple(k for k in days[di] if k != key), *days[di+1:])
    # Even if every other meal were a repeat, serving the slot must rank first.
    assert search.trip_cost(hotel, missing)[0]-search.trip_cost(hotel, days)[0] > .5*(search.meal_slots-1)
    assert search.violation > search.missing_rank


def test_a_move_over_the_cap_is_paid_for_by_cheaper_services(trip):
    cheaper = pricier_worse_copy(trip, 'food')
    search = RouteSearch(build_model(trip))
    hotel = next(iter(search.hotels))
    days = tuple(tuple(key for key in keys if not key.startswith(cheaper)) for keys in search.construct(hotel))
    days = search.best_insertion(hotel, days, 0, 'food:lunch') if 'food:lunch' not in days[0] else days
    search.limit = search.upper_cost(days)-1
    trimmed = search.fit_budget(days)
    assert trimmed is not None and search.upper_cost(trimmed) <= search.limit
    search.locked = {node.place_id for nodes in search.nodes for node in nodes.values()}
    assert search.fit_budget(days) is None


def test_full_model_starts_from_the_timed_route(trip):
    import time
    built = build_model(trip)
    route, _ = routed(trip)
    now = time.monotonic()
    seeded = seed_full_model(built, route, parameters(), now, now+10, engine_module.SolutionRecorder(built, None, None))
    assert seeded is not None
    assert service_rank(built, seeded)[0] == route.rank[0]
    assert service_rank(built, seeded)[1] == pytest.approx(route.rank[1], abs=.02)


def test_ceiling_allows_repeats_when_the_pool_has_too_few_restaurants(trip):
    for day in trip.time_constraints.days:
        day.meal_windows = [meal for meal in day.meal_windows if meal.type == 'lunch']
    built = build_model(trip)
    strict, loose = spending_ceiling(built, 5, 42), spending_ceiling(built, 5, 42, repeats=True)
    assert strict is None and loose is not None


def test_route_search_never_uses_a_dearer_identical_hotel(trip):
    trip.optimization.budget_profile = 'utilization'
    twin = trip.hotel_candidates[0].model_copy(deep=True, update={'place_id': 'twin', 'nightly_cost': 900_000})
    if twin.room_rate is not None:
        twin.room_rate = None
        trip.hotel_candidates[0].room_rate = None
    for matrix in (trip.travel_time_matrix, trip.travel_distance_matrix):
        i = matrix.locations.index(trip.hotel_candidates[0].place_id)
        for row in matrix.values:
            row.append(row[i])
        matrix.values.append(list(matrix.values[i]))
        matrix.locations.append('twin')
    trip.hotel_candidates.append(twin)
    assert 'twin' not in RouteSearch(build_model(trip)).hotels


def test_spending_ceiling_bounds_every_full_schedule(trip):
    built = build_model(trip)
    ceiling = spending_ceiling(built, 5, 42)
    model = built.model.clone()
    model.add(built.meal_priority == built.meal_priority_upper)
    model.maximize(built.cost_midpoint_twice)
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = 5
    if solver.solve(model) in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        assert ceiling is not None and solver.value(built.cost_midpoint_twice)/2 <= ceiling+1


def test_engine_falls_back_when_no_order_is_confirmed(trip, monkeypatch):
    calls = []
    monkeypatch.setattr(engine_module, 'search_routes', lambda *args: calls.append(1) or (None, []))
    p = trip
    template = [place for place in p.candidate_places]
    extra = []
    for copy in range(1+110//len(template)):
        for place in template:
            clone = place.model_copy(deep=True, update={'place_id': f'{place.place_id}-{copy}'})
            extra.append((place.place_id, clone))
    for matrix in (p.travel_time_matrix, p.travel_distance_matrix):
        origin = [matrix.locations.index(key) for key, _ in extra]
        rows = [row+[row[i] for i in origin] for row in matrix.values]
        matrix.values = rows+[list(rows[i]) for i in origin]
        matrix.locations = matrix.locations+[clone.place_id for _, clone in extra]
    p.candidate_places = template+[clone for _, clone in extra]
    p.price_snapshots = {}
    p.solver_config.time_limit_seconds = 8
    result = CPSATPlanningEngine().solve(p)
    assert calls
    assert result.statistics['incumbent_stage'] != 'route_search'
    assert result.native_status in {'OPTIMAL', 'FEASIBLE', 'UNKNOWN'}


def pricier_worse_copy(p, place_id):
    """Add the same venue at a lower price and a higher score."""
    source = next(place for place in p.candidate_places if place.place_id == place_id)
    better = source.model_copy(deep=True, update={'place_id': f'{place_id}-better', 'score_places': 100})
    if better.meal_scores:
        better.meal_scores = {role: 100 for role in better.meal_scores}
    source.estimated_total_cost.min += 50_000
    source.estimated_total_cost.max += 50_000
    p.price_snapshots.pop(place_id, None)
    for matrix in (p.travel_time_matrix, p.travel_distance_matrix):
        i = matrix.locations.index(place_id)
        for row in matrix.values:
            row.append(row[i])
        matrix.values.append(list(matrix.values[i]))
        matrix.locations.append(better.place_id)
    p.candidate_places.append(better)
    return better.place_id


@pytest.mark.parametrize('profile', ['utilization', 'economical', 'no_target', 'legacy'])
def test_dearer_and_worse_service_is_replaced_for_every_profile(trip, profile):
    trip.optimization.budget_profile = profile
    better = pricier_worse_copy(trip, 'park')
    search = RouteSearch(build_model(trip))
    hotel = next(iter(search.hotels))
    days = search.construct(hotel)
    days = next(option for di in range(len(days))
                if (option := search.best_insertion(hotel, days, di, 'park')))
    _, cleaned, swaps = search.drop_poor_value(hotel, days, float('inf'))
    keys = {key for route in cleaned for key in route}
    assert swaps and better in keys and 'park' not in keys


def test_a_requested_place_is_never_swapped_for_price(trip):
    pricier_worse_copy(trip, 'park')
    trip.must_visit_place_ids = ['park']
    search = RouteSearch(build_model(trip))
    hotel = next(iter(search.hotels))
    days = search.construct(hotel)
    _, cleaned, _ = search.drop_poor_value(hotel, days, float('inf'))
    assert 'park' in {key for route in cleaned for key in route}


def test_shortfall_message_separates_proof_from_an_unfinished_search():
    proven = dict(used_percent=74.3, target_status='proven_infeasible', reason='quality_ceiling_below_target',
                  price_ceiling_vnd=4_665_000, quality_ceiling_vnd=4_488_100)
    text = engine_module.budget_shortfall_message(proven, 5_000_000)
    assert '74,3%' in text and '89,8%' in text and 'Đã chứng minh' in text
    unfinished = proven | dict(target_status='not_found_within_deadline', reason='no_better_value_found_at_target')
    text = engine_module.budget_shortfall_message(unfinished, 5_000_000)
    assert '74,3%' in text and 'Chưa chứng minh' in text and 'Đã chứng minh' not in text
