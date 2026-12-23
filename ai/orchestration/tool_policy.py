"""Chat execution policy for registered business tools."""
from ai.tools.places.get_place_details import TOOL_NAME
from ai.schemas.travel_preferences import TOOL_NAME as PREFERENCES
from ai.schemas.favorite_places import TOOL_NAME as FAVORITES


class ChatToolPolicy:
    """A single writer per user input, even if the model changes call IDs."""
    parallel_tool_calls = False

    def __init__(self):
        self.place_rejection = None
        self.favorite_rejection = None
        self.preference_rejection = None

    def tools_for_step(self, available):
        # Profile results are terminal and validated locally. Their UI schema is not model input.
        available = [{key: value for key, value in tool.items() if key != 'output_schema'}
                     if tool['name'] == PREFERENCES else tool for tool in available]
        if self.preference_rejection is not None:
            return [tool for tool in available if tool['name'] == PREFERENCES]
        if self.place_rejection is not None:
            return [tool for tool in available if tool['name'] == TOOL_NAME]
        if self.favorite_rejection is not None:
            return [tool for tool in available if tool['name'] == FAVORITES]
        return available

    def on_validation_retry(self, result):
        if result.tool_name == PREFERENCES:
            self.preference_rejection = result
        if result.tool_name == TOOL_NAME:
            self.place_rejection = result
        if result.tool_name == FAVORITES:
            self.favorite_rejection = result

    def check_batch(self, calls, executed):
        if len(calls) != 1:
            return 'MULTIPLE_TOOL_CALLS'
        call = calls[0]
        if self.place_rejection is not None and call.name != TOOL_NAME:
            return 'PLACE_DETAILS_RETRY_REQUIRED'
        if self.favorite_rejection is not None and call.name != FAVORITES:
            return 'FAVORITES_RETRY_REQUIRED'
        if self.preference_rejection is not None and call.name != PREFERENCES:
            return 'PREFERENCES_RETRY_REQUIRED'
        if call.id in executed:
            return None  # The harness checks argument equality and replays the result.
        writers = {'plan_trip', 'recommend_destination'}
        if call.name == PREFERENCES and any(c.name in writers and not self.validation_rejected(result)
                                           for c, result in executed.values()):
            return 'PREFERENCES_AFTER_PLANNING'
        if call.name == FAVORITES and any(c.name in writers and c.arguments.get('action') != 'read_result'
                                          and not self.validation_rejected(result)
                                          for c, result in executed.values()):
            return 'FAVORITES_AFTER_PLANNING'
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
        return bool(result.tool_name in {TOOL_NAME, FAVORITES, PREFERENCES} or result.error or result.output['status'] != 'COMPLETED')
