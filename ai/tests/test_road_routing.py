from copy import deepcopy

import httpx
import pytest

from ai.config import AISettings
from ai.planning import road_routing
from ai.planning.road_routing import OSRMRoutingMatrix
from shared.contracts import RoadRoutingProvenance, RoutingEstimate, TravelMatrix
from shared.errors import ApplicationError

LOCATIONS = {"b": (11.94, 108.448), "a": (11.942, 108.442)}


@pytest.fixture(autouse=True)
def isolated_routing(monkeypatch):
    road_routing._cache.clear()
    monkeypatch.setattr(road_routing, '_wait_for_slot', lambda *args: None)


def response():
    return {"code": "Ok", "durations": [[0, 61], [125, 0]], "distances": [[0, 2345.1], [3456.8, 0]]}


def provider(body=None, *, mode="car", handler=None):
    calls = []

    def handle(request):
        calls.append(request)
        return httpx.Response(200, json=handler(request) if handler else body)

    client = httpx.Client(transport=httpx.MockTransport(handle))
    return OSRMRoutingMatrix(mode=mode, client=client), calls


def test_no_segment_identifies_only_a_valid_coordinate_in_request_order():
    routes, _ = provider({"code": "NoSegment", "message": "Could not find a matching segment for coordinate 1"})
    with pytest.raises(road_routing.UnroutablePlace) as error:
        routes.build(LOCATIONS)
    assert error.value.place_id == "b"
    routes, _ = provider({"code": "NoSegment", "message": "Could not find a matching segment for coordinate 2"})
    with pytest.raises(ApplicationError) as error:
        routes.build(LOCATIONS)
    assert not isinstance(error.value, road_routing.UnroutablePlace)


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


@pytest.mark.parametrize('change,code', [
    ({'code': 'NoRoute'}, 'road_route_unavailable'),
    ({'durations': [[0, None], [60, 0]]}, 'road_route_unavailable'),
    ({'distances': [[0, 5], [None, 0]]}, 'road_route_unavailable'),
    ({'fallback_speed_cells': [[0, 1]]}, 'road_route_unavailable'),
    ({'durations': [[0]]}, 'road_routing_invalid_response'),
    ({'distances': [[0, True], [1, 0]]}, 'road_routing_invalid_response'),
    ({'distances': [[0, -1], [1, 0]]}, 'road_routing_invalid_response'),
    ({'distances': [[0, 2**31], [1, 0]]}, 'road_routing_invalid_response'),
    ({'durations': [[1, 30], [20, 0]]}, 'road_routing_invalid_response'),
])
def test_missing_or_invalid_roads_fail_without_fallback_or_cache(change, code):
    payload = response() | change
    routes, calls = provider(payload)
    for _ in range(2):
        with pytest.raises(ApplicationError) as caught:
            routes.build(LOCATIONS)
        assert caught.value.code == code
    assert not road_routing._cache


def test_network_failure_and_unsupported_transit_do_not_produce_estimates():
    def offline(request):
        raise httpx.ConnectError('offline', request=request)

    routes = OSRMRoutingMatrix(mode='motorbike', client=httpx.Client(transport=httpx.MockTransport(offline)))
    with pytest.raises(ApplicationError) as caught:
        routes.build(LOCATIONS)
    assert caught.value.code == 'road_routing_failed' and caught.value.retryable
    with pytest.raises(ApplicationError) as caught:
        OSRMRoutingMatrix(mode='public_transport')
    assert caught.value.code == 'road_routing_unsupported_mode'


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
    assert len(calls) == 9
    assert len(result.time.values) == len(result.distance.values) == 101
    assert all(len(row) == 101 for row in result.time.values)
    assert result.time.values[0][-1] > 0 and result.time.values[-1][0] > 0
    assert result.distance.values[0][-1] != result.distance.values[-1][0]


def test_profiles_and_configured_server_are_preserved_as_route_evidence():
    settings = AISettings(osrm_base_url='https://roads.example', osrm_motorbike_base_url='https://moto.example')
    assert settings.build_routing_provider('car').base_url == 'https://roads.example'
    assert settings.build_routing_provider('xe máy').base_url == 'https://moto.example'
    assert not settings.build_routing_provider('xe máy').provenance.exclude
    routes, calls = provider(response(), mode='motorbike')
    result = routes.build(LOCATIONS)
    assert 'exclude' not in calls[0].url.params
    assert result.time.mode == 'motorbike'
    assert result.time.provenance.network_mode == 'car'
    walking = OSRMRoutingMatrix(mode='walking')
    assert walking.base_url.endswith('/routed-foot')
    assert walking.provenance.daily_distance_limit_m == 15000
    assert OSRMRoutingMatrix(mode='bicycle').base_url.endswith('/routed-bike')


def test_single_location_needs_no_transfer_and_invalid_coordinates_never_reach_http():
    routes, calls = provider(response())
    assert routes.build({'a': LOCATIONS['a']}).time.values == [[0]]
    with pytest.raises(ApplicationError) as caught:
        routes.build({'bad': (91, 10)})
    assert caught.value.code == 'invalid_routing_coordinates'
    assert not calls


def test_solver_and_validator_use_road_values_and_keep_their_provenance():
    import asyncio

    from ai.orchestration.mock_workflow import fixture
    from ai.planning.engine import CPSATPlanningEngine
    from ai.planning.validator import ItineraryValidator
    from shared.contracts import PlanningInput

    payload = fixture('planning_input')
    ids = payload['travel_time_matrix']['locations']
    table = [[0 if i == j else 120 for j in range(len(ids))] for i in range(len(ids))]
    routes, _ = provider({'code': 'Ok', 'durations': table,
                         'distances': [[value * 10 for value in row] for row in table]}, mode='motorbike')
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
    assert itinerary.routing_estimate.total_distance_m == itinerary.summary.total_travel_minutes * 600
    assert itinerary.road_access_points
    itinerary.road_access_points.clear()
    assert not ItineraryValidator().check(itinerary, planning).validation.is_valid
