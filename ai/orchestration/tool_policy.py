"""Chat execution policy for registered business tools."""
from ai.tools.places.get_place_details import TOOL_NAME
from ai.schemas.travel_preferences import TOOL_NAME as PREFERENCES
from ai.schemas.analysis_tools import TOOL_NAME as ANALYSIS
from ai.schemas.cost_tools import TOOL_NAME as COST
from ai.schemas.favorite_places import TOOL_NAME as FAVORITES
from ai.schemas.search_tools import TOOL_NAME as SEARCH
from ai.tools.routing.estimate_route import TOOL_NAME as ROUTE
from ai.tools.travel_information import TOOL_NAME as TRAVEL


class ChatToolPolicy:
    """A single writer per user input, even if the model changes call IDs."""
    parallel_tool_calls = True
    read_tools = frozenset({TOOL_NAME, TRAVEL, ROUTE, COST, SEARCH, ANALYSIS})

    @staticmethod
    def model_result(result):
        """Keep card images and route polylines in the receipt and raw trace only."""
        if result.tool_name not in {SEARCH, ROUTE} or result.error or result.output is None:
            return result
        facts = result.model_dump(mode='json', include={'output'})
        if result.tool_name == SEARCH:
            for item in facts['output'].get('items', []):
                place = item['place']
                place['photo_count'] = len(place.pop('photos', None) or [])
        else:
            for option in facts['output'].get('options', []):
                for leg in option['legs']:
                    leg['geometry_available'] = bool(leg.pop('geometry', None))
        return result.model_copy(update=facts)

    def __init__(self):
        self.place_rejection = None
        self.favorite_rejection = None
        self.preference_rejection = None
        self.route_rejection = None
        self.travel_rejection = None
        self.cost_rejection = None
        self.search_rejection = None
        self.analysis_rejection = None

    def tools_for_step(self, available):
        # Profile results are terminal and validated locally. Their UI schema is not model input.
        available = [{key: value for key, value in tool.items() if key != 'output_schema'}
                     if tool['name'] == PREFERENCES else tool for tool in available]
        if self.preference_rejection is not None:
            return [tool for tool in available if tool['name'] == PREFERENCES]
        if self.travel_rejection is not None:
            return [tool for tool in available if tool['name'] == TRAVEL]
        if self.place_rejection is not None:
            return [tool for tool in available if tool['name'] == TOOL_NAME]
        if self.favorite_rejection is not None:
            return [tool for tool in available if tool['name'] == FAVORITES]
        if self.route_rejection is not None:
            return [tool for tool in available if tool['name'] == ROUTE]
        if self.cost_rejection is not None:
            return [tool for tool in available if tool['name'] == COST]
        if self.search_rejection is not None:
            return [tool for tool in available if tool['name'] == SEARCH]
        if self.analysis_rejection is not None:
            return [tool for tool in available if tool['name'] == ANALYSIS]
        return available

    def on_validation_retry(self, result):
        if result.tool_name == PREFERENCES:
            self.preference_rejection = result
        if result.tool_name == TRAVEL:
            self.travel_rejection = result
        if result.tool_name == TOOL_NAME:
            self.place_rejection = result
        if result.tool_name == FAVORITES:
            self.favorite_rejection = result
        if result.tool_name == ROUTE:
            self.route_rejection = result
        if result.tool_name == COST:
            self.cost_rejection = result
        if result.tool_name == SEARCH:
            self.search_rejection = result
        if result.tool_name == ANALYSIS:
            self.analysis_rejection = result

    def check_batch(self, calls, executed):
        # Repeated venue reads belong in get_place_details.places; stateful tools stay isolated.
        if len(calls) > 1 and (any(call.name not in self.read_tools for call in calls)
                              or len({call.name for call in calls}) != len(calls)):
            return 'MULTIPLE_TOOL_CALLS'
        for call in calls:
            error = self._check_call(call, executed)
            if error:
                return error
        return None

    def _check_call(self, call, executed):
        if self.travel_rejection is not None and call.name != TRAVEL:
            return 'TRAVEL_INFORMATION_RETRY_REQUIRED'
        if self.place_rejection is not None and call.name != TOOL_NAME:
            return 'PLACE_DETAILS_RETRY_REQUIRED'
        if self.favorite_rejection is not None and call.name != FAVORITES:
            return 'FAVORITES_RETRY_REQUIRED'
        if self.preference_rejection is not None and call.name != PREFERENCES:
            return 'PREFERENCES_RETRY_REQUIRED'
        if self.route_rejection is not None and call.name != ROUTE:
            return 'ROUTE_RETRY_REQUIRED'
        if self.cost_rejection is not None and call.name != COST:
            return 'PLACE_COST_RETRY_REQUIRED'
        if self.search_rejection is not None and call.name != SEARCH:
            return 'PLACE_SEARCH_RETRY_REQUIRED'
        if self.analysis_rejection is not None and call.name != ANALYSIS:
            return 'ITINERARY_ANALYSIS_RETRY_REQUIRED'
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
        if call.name == COST and any(c.name in writers and not self.validation_rejected(result)
                                     for c, result in executed.values()):
            return 'PLACE_COST_AFTER_PLANNING'
        if call.name == SEARCH and any(c.name in writers and not self.validation_rejected(result)
                                       for c, result in executed.values()):
            return 'PLACE_SEARCH_AFTER_PLANNING'
        if call.name == ANALYSIS and any(c.name in writers and c.arguments.get('action') != 'read_result'
                                         and not self.validation_rejected(result)
                                         for c, result in executed.values()):
            return 'ITINERARY_ANALYSIS_AFTER_PLANNING'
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
        if result.error:
            return True
        if result.tool_name == TRAVEL and result.output.get('response_mode') == 'brief_weather':
            return True
        return bool(result.tool_name in {TOOL_NAME, FAVORITES, PREFERENCES, ROUTE, COST, SEARCH, ANALYSIS} or result.error
                    or result.output['status'] != 'COMPLETED')
