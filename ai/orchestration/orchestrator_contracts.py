"""Structured decisions and presentation output from the chat agents."""
from typing import Literal, Union

from pydantic import Field, create_model, model_validator
from ai.agents.llm import ToolCall, ToolPlan
from ai.agents.tools import ToolDefinition
from ai.schemas.analysis_tools import AnalyzeItineraryArgs
from ai.schemas.cost_tools import EstimatePlaceCostArgs
from ai.schemas.place_contracts import PlaceDetailsArgs
from ai.schemas.route_tools import EstimateRouteArgs
from ai.schemas.search_tools import SearchPlacesArgs
from ai.schemas.travel_information import TravelInformationArgs
from shared.contracts import Model, NonEmpty


def _plan_schema(tools):
    calls = tuple(create_model(f'{name}Call', __base__=ToolCall,
        name=(Literal[name], ...), arguments=(schema, ...)) for name, schema in tools)
    return create_model('ReadToolPlan', __base__=ToolPlan,
                        calls=(list[Union[calls]], Field(min_length=1, max_length=3)))


ReadToolPlan = _plan_schema([
    ('get_travel_information', TravelInformationArgs), ('get_place_details', PlaceDetailsArgs),
    ('estimate_route', EstimateRouteArgs), ('estimate_place_cost', EstimatePlaceCostArgs),
    ('search_places', SearchPlacesArgs), ('analyze_itinerary', AnalyzeItineraryArgs),
])


class FinishDecision(Model):
    kind: Literal['conversation', 'information', 'compose_results', 'destination_next_step', 'execute_tools']
    response_instruction: str = Field(max_length=4000)
    reply: NonEmpty | None = Field(default=None, max_length=6000)
    tool_plan: ReadToolPlan | None = None

    @model_validator(mode='after')
    def conversation_reply(self):
        if self.kind in {'compose_results', 'execute_tools'} and not self.response_instruction.strip():
            raise ValueError('compose_results requires nonblank response_instruction')
        if (self.kind == 'execute_tools') != (self.tool_plan is not None):
            raise ValueError('Only execute_tools requires a tool_plan')
        if self.kind in {'conversation', 'information'} and (self.reply is None or not self.reply.strip()):
            raise ValueError('conversation/information requires a nonblank reply')
        if self.kind not in {'conversation', 'information'} and self.reply is not None:
            raise ValueError('reply is only supported for conversation/information')
        return self


def decision_schema(registry, read_tools):
    """Publish the registered argument schemas, including their original validators."""
    plan = _plan_schema((tool.name, tool.input_schema) for tool in registry.list()
                        if isinstance(tool, ToolDefinition) and tool.name in read_tools)
    return create_model('OrchestratorDecision', __base__=FinishDecision, tool_plan=(plan | None, None))


class ComposerOutput(Model):
    text: NonEmpty = Field(max_length=6000)


class PlaceAnswerOutput(Model):
    text: NonEmpty = Field(max_length=600)
