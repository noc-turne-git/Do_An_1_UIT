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
