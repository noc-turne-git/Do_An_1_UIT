from pathlib import Path

import pytest
from ortools.sat.python import cp_model

from ai.planning import engine as engine_module
from ai.planning.engine import CPSATPlanningEngine
from ai.planning.extraction import extract_itinerary
from ai.planning.neighborhoods import search_routes, spending_ceiling, spends_better, time_order, timed as timed_route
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


def test_dearer_equivalent_does_not_replace_the_incumbent(trip):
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
    assert not spends_better(timed(dearer), timed(trip))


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
