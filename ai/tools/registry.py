"""Per-turn business registry. Schema-only declarations have no executable path."""
from ai.agents.tools import ToolDefinition, ToolRegistry, ToolSpec
from ai.schemas.place_contracts import BATCH_LIMIT, PlaceDetailsArgs, PlaceLookupResult
from ai.schemas.trip_tools import PlanTripArgs, PlanTripResult, RecommendDestinationArgs
from shared.travel_preferences import PATHS
from ai.schemas.travel_preferences import TravelPreferenceArgs, ManagementResult, TOOL_NAME as PREFERENCES
from ai.schemas.favorite_places import FavoriteArgs, FavoriteResult, TOOL_NAME as FAVORITES
from ai.schemas.analysis_tools import AnalyzeItineraryArgs, AnalyzeItineraryResult, TOOL_NAME as ANALYZE_ITINERARY
from ai.tools.itinerary.analyze_itinerary import TOOL_TIMEOUT_SECONDS as ANALYSIS_TIMEOUT_SECONDS
from ai.schemas.cost_tools import EstimatePlaceCostArgs, EstimatePlaceCostResult, TOOL_NAME as ESTIMATE_COST
from ai.tools.budget.estimate_place_cost import TOOL_TIMEOUT_SECONDS as COST_TIMEOUT_SECONDS
from ai.tools.places.get_place_details import TOOL_NAME, TOOL_TIMEOUT_SECONDS
from ai.schemas.search_tools import SearchPlacesArgs, SearchPlacesResult, TOOL_NAME as SEARCH_PLACES
from ai.tools.places.search_places import TOOL_TIMEOUT_SECONDS as SEARCH_TIMEOUT_SECONDS
from ai.schemas.route_tools import EstimateRouteArgs, EstimateRouteResult
from ai.tools.routing.estimate_route import TOOL_NAME as ESTIMATE_ROUTE
from ai.schemas.travel_information import TravelInformationArgs, TravelInformationResult


def business_tools(plan_trip, *, timeout, recommend_destination=None, get_place_details=None, estimate_route=None,
                   manage_favorite_places=None, manage_travel_preferences=None, get_travel_information=None,
                   estimate_place_cost=None, search_places=None, analyze_itinerary=None):
    tools = ToolRegistry()
    if get_travel_information is not None:
        tools.register(ToolDefinition(name='get_travel_information', input_schema=TravelInformationArgs,
            output_schema=TravelInformationResult, handler=get_travel_information, timeout=30,
            description='Lấy dự báo Open-Meteo hoặc thông tin web cập nhật có nguồn qua Tavily basic.',
            side_effects=False))
    tools.register(ToolDefinition(name='plan_trip',
        description='Xử lý yêu cầu lập lịch, sửa hoặc tiếp tục lịch, đọc kết quả đã lưu '
                    'hoặc xử lý lựa chọn trong một lượt tư vấn điểm đến. Câu hỏi thông tin dùng luồng tra cứu.',
        input_schema=PlanTripArgs, output_schema=PlanTripResult, handler=plan_trip,
        timeout=timeout, propagate_exceptions=True))
    if recommend_destination is not None:
        tools.register(ToolDefinition(name='recommend_destination',
            description='Gợi ý tối đa ba điểm đến từ available_destinations trước khi lập lịch.',
            input_schema=RecommendDestinationArgs, output_schema=PlanTripResult,
            handler=recommend_destination, timeout=timeout, propagate_exceptions=True))
    if analyze_itinerary is not None:
        tools.register(ToolDefinition(name=ANALYZE_ITINERARY, input_schema=AnalyzeItineraryArgs,
            output_schema=AnalyzeItineraryResult, handler=analyze_itinerary, timeout=ANALYSIS_TIMEOUT_SECONDS,
            description='Phân tích lịch trình đã chấp nhận: chi phí, di chuyển, mật độ, mức phù hợp, dữ kiện về lựa chọn '
                        'và điểm có thể cải thiện. Chỉ đọc, không lập hay sửa lịch.',
            side_effects=False))
    search = dict(name=SEARCH_PLACES, input_schema=SearchPlacesArgs,
                  description='Tìm và gợi ý địa điểm trong catalog theo khu vực, danh mục, giá, khoảng cách hoặc sở thích. '
                              'Chỉ đọc, không lập hay sửa lịch.')
    if search_places is not None:
        tools.register(ToolDefinition(**search, output_schema=SearchPlacesResult, handler=search_places,
                                      timeout=SEARCH_TIMEOUT_SECONDS, side_effects=False))
    else:
        tools.register(ToolSpec(**search))
    if get_place_details is not None:
        tools.register(ToolDefinition(name=TOOL_NAME, input_schema=PlaceDetailsArgs, output_schema=PlaceLookupResult,
            description=f'Đọc dữ kiện catalog của tối đa {BATCH_LIMIT} địa điểm trong một lần gọi, '
                        'theo tên, mã đã cung cấp hoặc tham chiếu hội thoại/lịch trình.',
            handler=get_place_details, timeout=TOOL_TIMEOUT_SECONDS, side_effects=False))
    if estimate_route is not None:
        tools.register(ToolDefinition(name=ESTIMATE_ROUTE, input_schema=EstimateRouteArgs,
            output_schema=EstimateRouteResult,
            description='Ước tính tuyến theo thứ tự giữa 2–5 địa điểm bằng ô tô, xe máy, xe đạp, đi bộ hoặc so sánh.',
            handler=estimate_route, timeout=40, side_effects=False))
    if manage_favorite_places is not None:
        tools.register(ToolDefinition(name=FAVORITES, input_schema=FavoriteArgs, output_schema=FavoriteResult,
            description='Lưu, xem, sửa ghi chú hoặc gỡ địa điểm yêu thích của tài khoản. '
                        'Thao tác thay đổi tạo thẻ xác nhận cho người dùng.',
            handler=manage_favorite_places, timeout=10, side_effects=False))
    if manage_travel_preferences is not None:
        tools.register(ToolDefinition(name=PREFERENCES, input_schema=TravelPreferenceArgs, output_schema=ManagementResult,
            description=('Manage long-term travel preferences explicitly requested by the user. Includes nextTrip; excludes trip-only preferences and saved places. '
                'Use these exact onboarding choices; Other requires {option: Other, text: ...}. '
                + ' | '.join(f'{path}: {", ".join(spec.choices)}' for path, spec in PATHS.items() if spec.choices)),
            handler=manage_travel_preferences, timeout=10, side_effects=False))
    cost = dict(name=ESTIMATE_COST, input_schema=EstimatePlaceCostArgs,
                description=f'Tính chi phí của tối đa {BATCH_LIMIT} địa điểm hoặc tiền ăn theo khu vực '
                            'theo số người, phòng, đêm, bữa. Chỉ đọc, không lập hay sửa lịch.')
    if estimate_place_cost is not None:
        tools.register(ToolDefinition(**cost, output_schema=EstimatePlaceCostResult, handler=estimate_place_cost,
                                      timeout=COST_TIMEOUT_SECONDS, side_effects=False))
    else:
        tools.register(ToolSpec(**cost))
    return tools
