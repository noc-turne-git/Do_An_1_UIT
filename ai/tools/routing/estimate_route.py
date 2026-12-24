"""Resolve requested places and return ordered road estimates with provenance."""
import asyncio
from ai.schemas.place_contracts import PlaceDetailsArgs, PlaceDetailField, PlaceBatchResult
from ai.schemas.route_tools import EstimateRouteArgs, EstimateRouteResult, RouteLeg, RouteOption, RouteStop
from ai.tools.places.get_place_details import PlaceDetailsTool

TOOL_NAME = 'estimate_route'
SUPPORTED = {'car', 'motorbike', 'bicycle', 'walking'}

class EstimateRouteTool:
    def __init__(self, context, reader, resolver, settings):
        self.place_tool = PlaceDetailsTool(context, reader, resolver)
        self.settings = settings

    async def execute(self, args: EstimateRouteArgs) -> EstimateRouteResult:
        if any(mode not in SUPPORTED for mode in args.modes):
            return EstimateRouteResult(status='FAILED', error_code='UNSUPPORTED_TRANSPORT_MODE',
                message='Chưa có dữ liệu định tuyến phù hợp cho giao thông công cộng.')
        if any(item.place_id is None and item.place_name is None and item.reference_id is None for item in args.places):
            return EstimateRouteResult(status='NEEDS_INPUT', message='Bạn cho mình tên hoặc khu vực của các địa điểm nhé.')
        raw = await self.place_tool.execute(PlaceDetailsArgs(places=args.places,
            fields=[PlaceDetailField.COORDINATES]))
        if not isinstance(raw, PlaceBatchResult):
            return EstimateRouteResult(status='FAILED',
                error_code=getattr(raw, 'error_code', None) or 'INVALID_PLACE_RESULT',
                message='Mình chưa thể xác minh đầy đủ địa điểm được yêu cầu.')
        if any(item.result.status == 'NEEDS_CHOICE' for item in raw.items):
            choices = [choice.model_dump(mode='json') for item in raw.items
                       if item.result.status == 'NEEDS_CHOICE' for choice in item.result.choices]
            return EstimateRouteResult(status='NEEDS_CHOICE', choices=choices,
                message='Có địa điểm trùng tên. Bạn chọn đúng địa điểm giúp mình nhé.')
        if any(item.result.status == 'NEEDS_INPUT' for item in raw.items):
            return EstimateRouteResult(status='NEEDS_INPUT', message='Mình cần thêm khu vực hoặc tên cụ thể để xác định địa điểm.')
        failed = next((item.result for item in raw.items if item.result.status == 'FAILED'), None)
        if failed is not None:
            return EstimateRouteResult(status='FAILED', error_code=failed.error_code or 'PLACE_LOOKUP_FAILED',
                message='Mình chưa thể xác minh đầy đủ địa điểm được yêu cầu.')
        found = [item.result.place if item.result.status == 'FOUND' else None for item in raw.items]
        if any(place is None for place in found):
            return EstimateRouteResult(status='FAILED', error_code='PLACE_NOT_FOUND',
                message='Mình chưa tìm thấy đầy đủ các địa điểm trong danh mục.')
        stops = [RouteStop(place_id=place.place_id, name=place.name,
            latitude=place.latitude, longitude=place.longitude) for place in found]
        if any(stop.latitude is None or stop.longitude is None for stop in stops):
            return EstimateRouteResult(status='FAILED', error_code='MISSING_COORDINATES',
                stops=stops, message='Một hoặc nhiều địa điểm chưa có tọa độ trong danh mục nên chưa thể tính tuyến.')
        options = []
        for mode in args.modes:
            provider = self.settings.build_routing_provider(mode)
            locations = {stop.place_id: (stop.latitude, stop.longitude) for stop in stops}
            matrices = await asyncio.to_thread(provider.build, locations)
            index = {place_id: i for i, place_id in enumerate(matrices.distance.locations)}
            legs = []
            for origin, destination in zip(stops, stops[1:]):
                i, j = index[origin.place_id], index[destination.place_id]
                distance = matrices.distance.values[i][j]
                duration = matrices.time.values[i][j]
                if distance is None or duration is None:
                    return EstimateRouteResult(status='FAILED', error_code='NO_ROUTE', stops=stops,
                        message='Không tìm thấy tuyến đường giữa một số địa điểm.')
                estimated = (i, j) in matrices.distance.estimated_pairs
                route_geometry = getattr(provider, 'route_geometry', None)
                geometry = (await asyncio.to_thread(route_geometry,
                    (origin.latitude, origin.longitude), (destination.latitude, destination.longitude))
                    if not estimated and route_geometry else None)
                if not estimated and geometry is None:
                    estimator = getattr(provider, 'estimator', provider)
                    duration, distance = await asyncio.to_thread(estimator.estimate,
                        (origin.latitude, origin.longitude), (destination.latitude, destination.longitude))
                    duration_minutes, distance_m = duration, distance
                    estimated = True
                else:
                    duration_minutes, distance_m = duration, distance
                legs.append(RouteLeg(from_place_id=origin.place_id, to_place_id=destination.place_id,
                    distance_m=distance_m, duration_minutes=duration_minutes, method='HAVERSINE' if estimated else 'OSRM',
                    geometry=geometry if not estimated else None))
            options.append(RouteOption(mode=mode, distance_m=sum(leg.distance_m for leg in legs),
                duration_minutes=sum(leg.duration_minutes for leg in legs),
                estimated=any(leg.method == 'HAVERSINE' for leg in legs), legs=legs))
        return EstimateRouteResult(status='COMPLETED', stops=stops, options=options)
