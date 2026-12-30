import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from ai.planning.routing_matrix import HaversineRoutingMatrix
from ai.schemas.place_contracts import PlaceBatchItem, PlaceBatchResult, PlaceDetailsData, PlaceDetailsResult, PlaceDetailField, PlaceReference, PlaceResolution
from ai.schemas.route_tools import EstimateRouteArgs
from ai.tools.routing.estimate_route import EstimateRouteTool


def args(modes=('car',), selectors=None):
    selectors = selectors or [dict(place_name='A'), dict(place_name='B')]
    return EstimateRouteArgs(places=selectors, modes=list(modes))


def found(place_id, name, lat, lon):
    return PlaceDetailsResult(status='FOUND', requested_fields=[PlaceDetailField.COORDINATES],
        place=PlaceDetailsData(place_id=place_id, name=name, latitude=lat, longitude=lon))


def batch(*results):
    return PlaceBatchResult(items=[PlaceBatchItem(request_index=i, result=result)
        for i, result in enumerate(results, 1)])


def fallback_provider(mode):
    provider = HaversineRoutingMatrix(mode=mode)
    provider.route_geometry = lambda *_: None
    return provider


def run(coro):
    return asyncio.run(coro)


def test_two_stops_falls_back_without_drawing_geometry():
    place_tool = SimpleNamespace(execute=AsyncMock(return_value=batch(
        found('a', 'A', 10, 106), found('b', 'B', 11, 107))))
    tool = EstimateRouteTool.__new__(EstimateRouteTool)
    tool.place_tool = place_tool
    tool.settings = SimpleNamespace(build_routing_provider=fallback_provider)
    # Haversine itself is the exact fallback provider used when no OSRM graph exists.
    result = run(tool.execute(args()))
    assert result.status == 'COMPLETED'
    assert [stop.name for stop in result.stops] == ['A', 'B']
    assert result.options[0].estimated is True
    assert result.options[0].legs[0].method == 'HAVERSINE'
    assert result.options[0].legs[0].geometry is None


@pytest.mark.parametrize('geometry', [None, [[106.0, 10.0], [107.0, 11.0]]])
def test_osrm_numbers_are_preserved_when_geometry_is_missing(geometry):
    from ai.planning.routing_matrix import RoutingMatrices
    from shared.contracts import RoadRoutingProvenance, TravelMatrix

    provenance = RoadRoutingProvenance(source_url='http://localhost:5000', network_mode='car')
    matrices = RoutingMatrices(
        time=TravelMatrix(locations=['a', 'b'], mode='car', unit='minutes',
            values=[[0, 31], [32, 0]], provenance=provenance),
        distance=TravelMatrix(locations=['a', 'b'], mode='car', unit='m',
            values=[[0, 25481], [25000, 0]], provenance=provenance))
    tool = EstimateRouteTool.__new__(EstimateRouteTool)
    tool.place_tool = SimpleNamespace(execute=AsyncMock(return_value=batch(
        found('a', 'A', 10, 106), found('b', 'B', 11, 107))))
    estimator = SimpleNamespace(estimate=lambda *_: pytest.fail('OSRM numbers must not be replaced'))
    provider = SimpleNamespace(build=lambda _: matrices, route_geometry=lambda *_: geometry,
                               estimator=estimator)
    tool.settings = SimpleNamespace(build_routing_provider=lambda _: provider)
    result = run(tool.execute(args()))
    option = result.options[0]
    assert (option.distance_m, option.duration_minutes, option.estimated) == (25481, 31, False)
    assert option.legs[0].method == 'OSRM'
    assert option.legs[0].geometry == geometry


def test_full_estimated_matrix_does_not_try_to_fetch_road_geometry():
    tool = EstimateRouteTool.__new__(EstimateRouteTool)
    tool.place_tool = SimpleNamespace(execute=AsyncMock(return_value=batch(
        found('a', 'A', 10, 106), found('b', 'B', 11, 107))))
    provider = HaversineRoutingMatrix(mode='motorbike')
    provider.route_geometry = lambda *_: pytest.fail('Estimated coordinates are not a road route')
    tool.settings = SimpleNamespace(build_routing_provider=lambda _: provider)
    result = run(tool.execute(args(('motorbike',))))
    assert result.options[0].estimated is True
    assert result.options[0].legs[0].method == 'HAVERSINE'


def test_multiple_stops_and_modes_preserve_requested_order():
    place_tool = SimpleNamespace(execute=AsyncMock(return_value=batch(*[
        found(key, key.upper(), 10 + i, 106 + i) for i, key in enumerate('abc')])))
    tool = EstimateRouteTool.__new__(EstimateRouteTool)
    tool.place_tool = place_tool
    tool.settings = SimpleNamespace(build_routing_provider=fallback_provider)
    result = run(tool.execute(args(('walking', 'car'), [dict(place_name=x.upper()) for x in 'abc'])))
    assert [stop.place_id for stop in result.stops] == list('abc')
    assert [option.mode for option in result.options] == ['walking', 'car']
    assert [len(option.legs) for option in result.options] == [2, 2]


def test_conversation_place_reference_is_resolved_through_catalog_reader():
    from ai.tools.routing.estimate_route import EstimateRouteTool
    refs = (PlaceReference(place_id='a', name='A', source='itinerary', reference_id='itinerary:1'),)
    reader = SimpleNamespace(read_details_batch=AsyncMock(return_value={
        'a': found('a', 'A', 10, 106).model_copy(update={'requested_fields': [PlaceDetailField.COORDINATES]}),
        'b': found('b', 'B', 11, 107),
    }))
    resolver = SimpleNamespace(resolve_batch=AsyncMock(return_value=[
        PlaceResolution(place_id='a'), PlaceResolution(place_id='b')]))
    context = SimpleNamespace(place_refs=refs, content='Route from itinerary stop to B', place_choice_fields=None)
    tool = EstimateRouteTool(context, reader, resolver, SimpleNamespace(build_routing_provider=fallback_provider))
    result = run(tool.execute(args(selectors=[dict(reference_id='itinerary:1'), dict(place_name='B')])))
    assert result.status == 'COMPLETED'
    assert result.stops[0].place_id == 'a'
    reader.read_details_batch.assert_awaited_once()
    resolver.resolve_batch.assert_awaited_once()


def test_missing_coordinates_and_ambiguous_places_return_structured_status():
    tool = EstimateRouteTool.__new__(EstimateRouteTool)
    tool.settings = SimpleNamespace()
    tool.place_tool = SimpleNamespace(execute=AsyncMock(return_value=batch(
        found('a', 'A', 10, 106), found('b', 'B', None, None))))
    missing = run(tool.execute(args()))
    assert missing.status == 'FAILED' and missing.error_code == 'MISSING_COORDINATES'
    tool.place_tool.execute.return_value = batch(PlaceDetailsResult(status='NEEDS_CHOICE',
        requested_fields=[PlaceDetailField.COORDINATES], choices=[PlaceReference(place_id='x', name='X',
            reference_id='choice:x', source='choice', position=1)]))
    ambiguous = run(tool.execute(args()))
    assert ambiguous.status == 'NEEDS_CHOICE' and ambiguous.choices[0]['place_id'] == 'x'


def test_public_transport_is_rejected_without_routing_provider():
    tool = EstimateRouteTool.__new__(EstimateRouteTool)
    tool.settings = SimpleNamespace(build_routing_provider=lambda _: pytest.fail('provider must not be called'))
    tool.place_tool = SimpleNamespace(execute=AsyncMock())
    result = run(tool.execute(args(('public_transport',))))
    assert result.status == 'FAILED' and result.error_code == 'UNSUPPORTED_TRANSPORT_MODE'
    tool.place_tool.execute.assert_not_awaited()


@pytest.mark.parametrize('modes,stops', [(['car'], ['A', 'B']),
    (['walking'], ['X', 'Y', 'Z']), (['bicycle', 'motorbike'], ['One', 'Two'])])
def test_successful_route_reaches_chat_router_without_another_model_step(monkeypatch, modes, stops):
    from ai.agents.llm import MockLLMAdapter
    from ai.schemas.route_tools import EstimateRouteResult, RouteOption, RouteStop
    from orchestrator_support import chat
    from test_graph_workflow import workflow

    outcome = EstimateRouteResult(status='COMPLETED', stops=[RouteStop(place_id=name,
        name=name, latitude=10, longitude=106) for name in stops], options=[RouteOption(
            mode=mode, distance_m=1000, duration_minutes=12, estimated=True, legs=[]) for mode in modes])
    execute = AsyncMock(return_value=outcome)
    monkeypatch.setattr(EstimateRouteTool, 'execute', execute)
    model = MockLLMAdapter([{'kind': 'tools', 'tool_calls': [{'id': 'route', 'name': 'estimate_route',
        'arguments': {'places': [{'place_name': name} for name in stops], 'modes': modes}}]}])
    graph = workflow()
    graph.run_turn = AsyncMock(side_effect=AssertionError('Route must not run planning'))
    turn = chat(graph, 'Travel time', llm=model, place_reader=object(), place_resolver=object())
    assert turn.error is None and turn.tool_status == 'COMPLETED'
    assert turn.route_result == outcome
    assert '12 phút' in turn.reply and '1.00 km' in turn.reply
    assert not turn.planning and turn.run is None
    assert len(model.requests) == 1
    graph.run_turn.assert_not_called()


def test_route_execution_error_preserves_the_runtime_error(monkeypatch):
    from ai.agents.llm import MockLLMAdapter
    from orchestrator_support import chat
    from test_graph_workflow import workflow

    monkeypatch.setattr(EstimateRouteTool, 'execute', AsyncMock(side_effect=RuntimeError('provider failed')))
    model = MockLLMAdapter([{'kind': 'tools', 'tool_calls': [{'id': 'route', 'name': 'estimate_route',
        'arguments': {'places': [{'place_name': 'A'}, {'place_name': 'B'}], 'modes': ['car']}}]}])
    turn = chat(workflow(), 'Travel time', llm=model, place_reader=object(), place_resolver=object())
    assert turn.error == turn.tool_status == 'TOOL_EXECUTION_ERROR'
    assert turn.route_result is None
    assert not turn.planning and len(model.requests) == 1


@pytest.mark.parametrize('estimated', [True, False])
def test_route_reply_explains_coordinate_estimate_or_missing_map_without_changing_numbers(monkeypatch, estimated):
    from ai.agents.llm import MockLLMAdapter
    from ai.schemas.route_tools import EstimateRouteResult, RouteLeg, RouteOption, RouteStop
    from orchestrator_support import chat
    from test_graph_workflow import workflow

    route = EstimateRouteResult(status='COMPLETED', stops=[
        RouteStop(place_id=name, name=name, latitude=10, longitude=106) for name in ['A', 'B']],
        options=[RouteOption(mode='car', distance_m=25481, duration_minutes=31, estimated=estimated,
            legs=[RouteLeg(from_place_id='A', to_place_id='B', distance_m=25481, duration_minutes=31,
                           method='HAVERSINE' if estimated else 'OSRM', geometry=None)])])
    monkeypatch.setattr(EstimateRouteTool, 'execute', AsyncMock(return_value=route))
    model = MockLLMAdapter([{'kind': 'tools', 'tool_calls': [{'id': 'route', 'name': 'estimate_route',
        'arguments': {'places': [{'place_name': 'A'}, {'place_name': 'B'}], 'modes': ['car']}}]}])
    turn = chat(workflow(), 'Travel time', llm=model, place_reader=object(), place_resolver=object())
    assert turn.route_result == route
    assert '31 phút' in turn.reply and '25.48 km' in turn.reply
    assert 'Haversine' not in turn.reply
    if estimated:
        assert 'ước tính theo vị trí hai điểm' in turn.reply
    else:
        assert 'chưa tải được đường đi trên bản đồ' in turn.reply
    assert len(model.requests) == 1
