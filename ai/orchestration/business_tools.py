"""Per-turn business registry. Schema-only declarations have no executable path."""
from pydantic import Field, StrictInt

from ai.agents.tools import ToolDefinition, ToolRegistry, ToolSpec
from ai.orchestration.orchestrator_contracts import PlanTripArgs, PlanTripResult, RecommendDestinationArgs
from shared.contracts import Model, NonEmpty


class SearchPlaces(Model):
    query: NonEmpty
    area: str | None = None


class PlaceDetails(Model):
    place_id: NonEmpty


class PlaceCost(Model):
    place_ids: list[NonEmpty] = Field(min_length=1)
    party_size: StrictInt = Field(ge=1)


def business_tools(plan_trip, *, timeout, recommend_destination=None):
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
    tools.register(ToolSpec(name='get_place_details', input_schema=PlaceDetails,
        description='Tra cứu chi tiết một địa điểm đã biết ID.'))
    tools.register(ToolSpec(name='estimate_place_cost', input_schema=PlaceCost,
        description='Ước lượng chi phí riêng cho các địa điểm đã chọn.'))
    return tools


class ChatToolPolicy:
    """A single writer per user input, even if the model changes call IDs."""
    parallel_tool_calls = False

    def check_batch(self, calls, executed):
        if len(calls) != 1:
            return 'MULTIPLE_TOOL_CALLS'
        call = calls[0]
        if call.id in executed:
            return None  # The harness checks argument equality and replays the result.
        writers = {'plan_trip', 'recommend_destination'}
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
        return bool(result.error or result.output['status'] != 'COMPLETED')
