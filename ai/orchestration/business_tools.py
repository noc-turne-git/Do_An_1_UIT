"""Per-turn business registry. Schema-only declarations have no executable path."""
from pydantic import Field, StrictInt

from ai.agents.tools import ToolDefinition, ToolRegistry, ToolSpec
from ai.orchestration.orchestrator_contracts import PlanTripArgs, PlanTripResult, RecommendDestinationArgs
from ai.orchestration.place_contracts import BATCH_LIMIT, PlaceDetailsArgs, PlaceLookupResult
from ai.orchestration.place_tools import TOOL_NAME, TOOL_TIMEOUT_SECONDS
from shared.contracts import Model, NonEmpty


class SearchPlaces(Model):
    query: NonEmpty
    area: str | None = None


class PlaceCost(Model):
    place_ids: list[NonEmpty] = Field(min_length=1)
    party_size: StrictInt = Field(ge=1)


def business_tools(plan_trip, *, timeout, recommend_destination=None, get_place_details=None):
    tools = ToolRegistry()
    tools.register(ToolDefinition(name='plan_trip',
        description='Lập, sửa, tiếp tục chuyến đi, tư vấn chọn điểm đến hoặc đọc kết quả đã lưu.',
        input_schema=PlanTripArgs, output_schema=PlanTripResult, handler=plan_trip,
        timeout=timeout, propagate_exceptions=True))
    if recommend_destination is not None:
        tools.register(ToolDefinition(name='recommend_destination',
            description='Gợi ý tối đa ba điểm đến từ available_destinations trước khi lập lịch.',
            input_schema=RecommendDestinationArgs, output_schema=PlanTripResult,
            handler=recommend_destination, timeout=timeout, propagate_exceptions=True))
    tools.register(ToolSpec(name='search_places', input_schema=SearchPlaces,
        description='Tra cứu địa điểm độc lập theo từ khóa và khu vực.'))
    if get_place_details is not None:
        tools.register(ToolDefinition(name=TOOL_NAME, input_schema=PlaceDetailsArgs, output_schema=PlaceLookupResult,
            description=f'Đọc dữ kiện catalog của tối đa {BATCH_LIMIT} địa điểm trong một lần gọi, '
                        'theo tên, mã đã cung cấp hoặc tham chiếu hội thoại/lịch trình.',
            handler=get_place_details, timeout=TOOL_TIMEOUT_SECONDS, side_effects=False))
    tools.register(ToolSpec(name='estimate_place_cost', input_schema=PlaceCost,
        description='Ước lượng chi phí riêng cho các địa điểm đã chọn.'))
    return tools


class ChatToolPolicy:
    """A single writer per user input, even if the model changes call IDs."""
    parallel_tool_calls = False

    def __init__(self):
        self.place_rejection = None

    def tools_for_step(self, available):
        if self.place_rejection is not None:
            return [tool for tool in available if tool['name'] == TOOL_NAME]
        return available

    def on_validation_retry(self, result):
        if result.tool_name == TOOL_NAME:
            self.place_rejection = result

    def check_batch(self, calls, executed):
        if len(calls) != 1:
            return 'MULTIPLE_TOOL_CALLS'
        call = calls[0]
        if self.place_rejection is not None and call.name != TOOL_NAME:
            return 'PLACE_DETAILS_RETRY_REQUIRED'
        if call.id in executed:
            return None  # The harness checks argument equality and replays the result.
        writers = {'plan_trip', 'recommend_destination'}
        if call.name == TOOL_NAME and any(c.name in writers and not self.validation_rejected(result)
                                         for c, result in executed.values()):
            return 'PLACE_DETAILS_AFTER_PLANNING'
        if call.name in writers and call.arguments.get('action') != 'read_result':
            if any(c.name in writers and c.arguments.get('action') != 'read_result'
                   and not self.validation_rejected(result) for c, result in executed.values()):
                return 'DUPLICATE_PLANNING_UPDATE'
        return None

    def validation_rejected(self, result):
        if result.error:
            return result.error.code == 'INVALID_TOOL_ARGUMENTS'
        return bool(result.output.get('validation_error'))

    def stop_after(self, result):
        return bool(result.tool_name == TOOL_NAME or result.error or result.output['status'] != 'COMPLETED')
