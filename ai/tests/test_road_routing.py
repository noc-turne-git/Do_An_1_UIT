from copy import deepcopy

import httpx
import pytest

from ai.config import AISettings
from ai.planning import road_routing
from ai.planning.road_routing import OSRMRoutingMatrix, _wait_for_slot as wait_for_slot
from ai.planning.routing_matrix import HaversineRoutingMatrix
from shared.contracts import Itinerary, RoadRoutingProvenance, RoutingEstimate, TravelMatrix
from shared.errors import ApplicationError

LOCATIONS = {"b": (11.94, 108.448), "a": (11.942, 108.442)}


@pytest.mark.parametrize('url', ['http://127.0.0.1:5003', 'http://localhost:5000', 'http://[::1]:5000'])
def test_local_graphs_do_not_wait_for_the_public_server_quota(monkeypatch, url):
    monkeypatch.setattr(road_routing, 'sleep', lambda _: pytest.fail('Local graph must not be throttled'))
    wait_for_slot(url, 0)


def test_remote_servers_still_share_the_host_quota(monkeypatch):
    waits = []
    monkeypatch.setattr(road_routing, '_next_start', {})
    monkeypatch.setattr(road_routing, 'monotonic', lambda: 100)
    monkeypatch.setattr(road_routing, 'sleep', waits.append)
    wait_for_slot('https://router.project-osrm.org', 110)
    wait_for_slot('https://router.project-osrm.org', 110)
    assert waits == pytest.approx([0, 1.05])


@pytest.fixture(autouse=True)
def isolated_routing(monkeypatch):
    road_routing._cache.clear()
    monkeypatch.setattr(road_routing, '_wait_for_slot', lambda *args: None)


def response():
    return {"code": "Ok", "durations": [[0, 61], [125, 0]], "distances": [[0, 2345.1], [3456.8, 0]]}


def provider(body=None, *, mode="car", handler=None, **settings):
    calls = []

    def handle(request):
        calls.append(request)
        result = handler(request) if handler else body
        return result if isinstance(result, httpx.Response) else httpx.Response(200, json=result)

    client = httpx.Client(transport=httpx.MockTransport(handle))
    return OSRMRoutingMatrix(mode=mode, client=client, **settings), calls


@pytest.mark.parametrize('reported_index,unsnapped', [(1, ['b']), (2, [])])
def test_no_segment_identifies_only_a_valid_coordinate_in_request_order(monkeypatch, reported_index, unsnapped):
    trace = []
    monkeypatch.setattr(road_routing, 'log_execution', lambda **event: trace.append(event))
    routes, _ = provider({"code": "NoSegment",
                          "message": f"Could not find a matching segment for coordinate {reported_index}"})
    result = routes.build(LOCATIONS)
    assert result.time.provenance.method == 'HAVERSINE'
    assert result.time.values[0][1] > 0
    assert trace[-1]['output']['unsnapped_ids'] == unsnapped
def test_no_segment_isolates_a_valid_coordinate_before_using_estimates():
    routes, calls = provider({"code": "NoSegment", "message": "Could not find a matching segment for coordinate 1"})
    assert routes.build(LOCATIONS) == HaversineRoutingMatrix(mode='car').build(LOCATIONS)
    assert len(calls) == 1
    routes, calls = provider({"code": "NoSegment", "message": "Could not find a matching segment for coordinate 2"})
    assert routes.build(LOCATIONS) == HaversineRoutingMatrix(mode='car').build(LOCATIONS)
    assert len(calls) > 1


def test_route_geometry_uses_osrm_route_api_and_returns_no_fake_geometry_on_error():
    def handle(request):
        return {"code": "Ok", "routes": [{"geometry": {"type": "LineString",
            "coordinates": [[108.442, 11.942], [108.445, 11.941], [108.448, 11.94]]}}]}
    routes, calls = provider(handler=handle)
    geometry = routes.route_geometry(LOCATIONS['a'], LOCATIONS['b'])
    assert geometry == [[108.442, 11.942], [108.445, 11.941], [108.448, 11.94]]
    assert calls[0].url.path.endswith('/route/v1/driving/108.442000,11.942000;108.448000,11.940000')
    assert calls[0].url.params['geometries'] == 'geojson'
    broken, _ = provider({'code': 'NoRoute'})
    assert broken.route_geometry(LOCATIONS['a'], LOCATIONS['b']) is None


def test_optional_geometry_rate_limit_failure_uses_estimate_fallback(monkeypatch):
    routes, _ = provider(response())
    monkeypatch.setattr(road_routing, '_wait_for_slot', lambda *_: (_ for _ in ()).throw(
        ApplicationError('road_routing_failed', 'busy', retryable=True)))
    assert routes.route_geometry(LOCATIONS['a'], LOCATIONS['b']) is None


def test_road_matrices_preserve_direction_and_provider_units_and_cache_valid_results():
    routes, calls = provider(response())
    result = routes.build(LOCATIONS)
    assert result.time.locations == result.distance.locations == ['a', 'b']
    assert result.time.values == [[0, 2], [3, 0]]
    assert result.distance.values == [[0, 2346], [3457, 0]]
    assert result.time.provenance == result.distance.provenance
    assert isinstance(result.time.provenance, RoadRoutingProvenance)
    assert TravelMatrix.model_validate_json(result.time.model_dump_json()) == result.time
    estimate = RoutingEstimate(mode='car', total_distance_m=2346, provenance=result.time.provenance)
    assert RoutingEstimate.model_validate_json(estimate.model_dump_json()) == estimate
    assert '108.442000,11.942000;108.448000,11.940000' in str(calls[0].url)
    assert calls[0].url.params['annotations'] == 'duration,distance'
    assert calls[0].url.params['radiuses'] == '500;500'
    assert 'fallback_speed' not in calls[0].url.params
    assert routes.build(dict(reversed(list(LOCATIONS.items())))) == result
    assert len(calls) == 1


@pytest.mark.parametrize('change,blocked_pair', [
    ({'durations': [[0, None], [60, 0]]}, (0, 1)),
    ({'distances': [[0, 5], [None, 0]]}, (1, 0)),
    ({'fallback_speed_cells': [[0, 1]]}, (0, 1)),
])
def test_confirmed_missing_route_remains_null_and_preserves_reverse_route(change, blocked_pair):
    routes, _ = provider(response() | change)
    result = routes.build(LOCATIONS)
    i, j = blocked_pair
    assert result.time.values[i][j] is result.distance.values[i][j] is None
    assert result.time.values[j][i] > 0 and result.distance.values[j][i] > 0
    assert not result.time.estimated_pairs


@pytest.mark.parametrize('code', ['NoRoute', 'NoTable'])
def test_aggregate_no_route_is_narrowed_without_estimates_for_blocked_pair(code):
    def handle(request):
        params = request.url.params
        points = request.url.path.rsplit('/', 1)[-1].split(';')
        if (len(params['sources']) > 1 or len(params['destinations']) > 1
                or points[int(params['sources'])].startswith('108.442000,')):
            return httpx.Response(400, json={'code': code})
        return {'code': 'Ok', 'durations': [[125]], 'distances': [[3456.8]]}

    routes, _ = provider(handler=handle)
    result = routes.build(LOCATIONS)
    assert result.time.values == [[0, None], [3, 0]]
    assert result.distance.values == [[0, None], [3457, 0]]


@pytest.mark.parametrize('distance', [True, -1, 2**31])
def test_malformed_cell_uses_mode_estimate_and_reverse_cell_remains_osrm(distance):
    routes, _ = provider(response() | {'distances': [[0, distance], [3456.8, 0]]})
    result = routes.build(LOCATIONS)
    estimate = HaversineRoutingMatrix(mode='car').build(LOCATIONS)
    assert result.distance.values[0][1] == estimate.distance.values[0][1] > 0
    assert result.distance.values[1][0] == 3457
    assert result.distance.estimated_pairs == [(0, 1)]
    assert result.distance.provenance.fallback.status == 'ESTIMATED'
    assert not road_routing._cache


@pytest.mark.parametrize('failure', [httpx.ConnectError, httpx.ReadTimeout, 429, 500, 503, 404])
def test_network_failure_produces_estimates(failure):
    def outage(request):
        if isinstance(failure, int):
            return httpx.Response(failure, text="unavailable")
        raise failure('offline', request=request)

    routes, calls = provider(handler=outage)
    assert routes.build(LOCATIONS) == HaversineRoutingMatrix(mode='car').build(LOCATIONS)
    assert len(calls) == 1
    assert not road_routing._cache


@pytest.mark.parametrize('bad_indices', [(1,), (1, 19, 41)])
def test_nosegment_replay_recovers_other_osrm_pairs_for_47_locations(bad_indices):
    locations = {f'p{i:02}': (11.94, 108.43 + i / 1000) for i in range(47)}
    locations['p01'] = (11.898378, 108.500212)  # Table coordinate 1 from conversation012/run003.
    unsnapped = {f"{locations[f'p{i:02}'][1]:.6f},{locations[f'p{i:02}'][0]:.6f}" for i in bad_indices}

    def table(request):
        points = request.url.path.rsplit('/', 1)[-1].split(';')
        for index, point in enumerate(points):
            if point in unsnapped:
                return httpx.Response(400, json={
                    'code': 'NoSegment', 'message': f'Could not find a matching segment for coordinate {index}'})
        matrix = [[0 if i == j else 120 for j in range(len(points))] for i in range(len(points))]
        return {'code': 'Ok', 'durations': matrix, 'distances': matrix}

    routes, calls = provider(handler=table)
    result = routes.build(locations)
    assert len(calls) == len(bad_indices) + 1
    assert result.time.values[0][2] == 2 and result.distance.values[0][2] == 120
    assert set(result.time.estimated_pairs) == {
        (i, j) for i in range(47) for j in range(47) if i != j and (i in bad_indices or j in bad_indices)}
    assert result.distance.values[0][1] > 120 and result.time.values[0][1] > 0
    assert result.time.provenance.fallback.method == 'HAVERSINE'
    assert TravelMatrix.model_validate_json(result.distance.model_dump_json()) == result.distance


def test_large_pools_use_directed_blocks_without_losing_rows_or_columns():
    locations = {f'p{i:03}': (11, 108 + i / 1000) for i in range(101)}

    def table(request):
        coordinates = [float(point.split(',')[0]) for point in request.url.path.split('/')[-1].split(';')]
        sources = [int(i) for i in request.url.params['sources'].split(';')]
        destinations = [int(i) for i in request.url.params['destinations'].split(';')]
        assert len(coordinates) <= 100
        values = [[0 if s == d else abs(coordinates[s] - coordinates[d]) * 10000 + (10 if coordinates[s] < coordinates[d] else 20)
                   for d in destinations] for s in sources]
        return {'code': 'Ok', 'durations': deepcopy(values), 'distances': values}

    routes, calls = provider(handler=table)
    result = routes.build(locations)
    assert len(calls) == 8  # The singleton diagonal requires no transfer.
    assert len(result.time.values) == len(result.distance.values) == 101
    assert all(len(row) == 101 for row in result.time.values)
    assert result.time.values[0][-1] > 0 and result.time.values[-1][0] > 0
    assert result.distance.values[0][-1] != result.distance.values[-1][0]


def test_profiles_and_configured_server_are_preserved_as_route_evidence():
    settings = AISettings(osrm_base_url='https://roads.example', osrm_motorbike_base_url='https://moto.example')
    assert settings.build_routing_provider('car').base_url == 'https://roads.example'
    assert settings.build_routing_provider('xe máy').base_url == 'https://moto.example'
    assert not settings.build_routing_provider('xe máy').provenance.exclude
    routes, calls = provider(response(), mode='motorbike', motorbike_base_url='https://moto.example')
    result = routes.build(LOCATIONS)
    assert 'exclude' not in calls[0].url.params
    assert result.time.mode == 'motorbike'
    assert result.time.provenance.network_mode == 'motorbike'
    walking = OSRMRoutingMatrix(mode='walking')
    assert walking.base_url.endswith('/routed-foot')
    assert walking.provenance.daily_distance_limit_m == 15000
    assert OSRMRoutingMatrix(mode='bicycle').base_url.endswith('/routed-bike')


@pytest.mark.parametrize('mode,default_network', [
    ('walking', 'walking'), ('bicycle', 'bicycle'), ('motorbike', None),
    ('car', 'car'), ('public_transport', None),
])
def test_modes_use_matching_graph_or_their_own_estimates(mode, default_network):
    routes, calls = provider(response(), mode=mode)
    result = routes.build(LOCATIONS)
    if default_network is None:
        assert not calls
        assert result == HaversineRoutingMatrix(mode=mode).build(LOCATIONS)
    else:
        assert result.time.provenance.network_mode == default_network
        assert calls[0].url.host == ('router.project-osrm.org' if mode == 'car' else 'routing.openstreetmap.de')
        road_routing._cache.clear()
        routes, _ = provider(handler=lambda _: httpx.Response(503, json={}), mode=mode)
        assert routes.build(LOCATIONS) == HaversineRoutingMatrix(mode=mode).build(LOCATIONS)


def test_invalid_coordinates_are_isolated_and_coincident_transfers_can_be_zero():
    routes, calls = provider(response())
    assert routes.build({'a': LOCATIONS['a']}).time.values == [[0]]
    result = routes.build({'a': LOCATIONS['a'], 'b': LOCATIONS['a'], 'bad': (91, 10), 'nan': (float('nan'), 10)})
    assert result.time.values == [[0, 0, None, None], [0, 0, None, None], [None] * 4, [None] * 4]
    assert result.distance.values == result.time.values
    assert not calls


def test_solver_and_validator_use_road_values_and_keep_their_provenance():
    import asyncio

    from ai.workflows.planning.mock_workflow import fixture
    from ai.planning.engine import CPSATPlanningEngine
    from ai.planning.validator import ItineraryValidator
    from shared.contracts import PlanningInput

    payload = fixture('planning_input')
    ids = payload['travel_time_matrix']['locations']
    table = [[0 if i == j else 120 for j in range(len(ids))] for i in range(len(ids))]
    distances = [[value * 10 for value in row] for row in table]
    required = payload['candidate_places'][0]['place_id']
    payload['must_visit_place_ids'] = [required]
    required_index = sorted(ids).index(required)
    for j in range(len(ids)):
        if j != required_index:
            distances[required_index][j] = distances[j][required_index] = 'unavailable'
    routes, _ = provider({'code': 'Ok', 'durations': table,
                          'distances': distances}, mode='motorbike', motorbike_base_url='https://moto.example')
    matrices = routes.build({place_id: (11.94, 108.44 + i / 1000) for i, place_id in enumerate(ids)})
    payload.update(travel_time_matrix=matrices.time.model_dump(), travel_distance_matrix=matrices.distance.model_dump())
    payload['road_access_points'] = {key: dict(latitude=11.94, longitude=108.44+i/1000, label='Pier')
                                     for i, key in enumerate(ids) if not key.startswith('__VIRTUAL')}
    planning = PlanningInput.model_validate(payload)
    itinerary = CPSATPlanningEngine().solve(planning).itinerary
    validation = asyncio.run(ItineraryValidator().validate(itinerary, planning))
    assert itinerary.status == 'feasible'
    assert validation.is_valid and validation.suggested_action == 'accept'
    assert itinerary.routing_estimate.provenance == matrices.distance.provenance
    assert itinerary.routing_estimate.total_distance_m > 0
    assert itinerary.road_access_points
    legs = itinerary.routing_estimate.legs
    assert any(leg.method == 'HAVERSINE' and required in (leg.from_place_id, leg.to_place_id) for leg in legs)
    assert sum(leg.distance_m for leg in legs) == itinerary.routing_estimate.total_distance_m
    assert sum(leg.duration_minutes for leg in legs) == itinerary.summary.total_travel_minutes
    assert Itinerary.model_validate_json(itinerary.model_dump_json()) == itinerary
    leg = next(leg for leg in legs if leg.method == 'HAVERSINE')
    leg.method = 'OSRM'
    assert not asyncio.run(ItineraryValidator().validate(itinerary, planning)).is_valid
    assert itinerary.road_access_points
    itinerary.road_access_points.clear()
    assert not ItineraryValidator().check(itinerary, planning).validation.is_valid
