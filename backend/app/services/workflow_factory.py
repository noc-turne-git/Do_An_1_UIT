"""Wire production providers without loading sample workflow components."""
from dataclasses import dataclass

from fastapi import HTTPException, Request

from ai.agents.destination.agent import CatalogDestinationAgent
from ai.agents.recommendation.agent import GoogleRecommendationAgent
from ai.interface import GraphLimits, LangGraphOrchestrator
from ai.planning.constraint_planner import DeterministicConstraintPlanner, PlannerDefaults
from ai.planning.engine import CPSATPlanningEngine
from ai.planning.validator import ItineraryValidator
from app.repositories.budget_catalog import BudgetCatalog
from app.services.budget import build_budget_agent
from shared.contracts import TripRequest


class StructuredInput:
    async def parse(self, prompt, *, current_date, context, previous_request=None):
        # Free text is extracted by ai.interface.run_turn before this node.
        return TripRequest.model_validate(context['trip_request'])


class AcceptedSummary:
    async def explain(self, itinerary, validation):
        return itinerary.summary.summary_message


@dataclass
class Providers:
    request_parser: StructuredInput
    destination_agent: CatalogDestinationAgent
    constraint_planner: DeterministicConstraintPlanner
    place_agent: GoogleRecommendationAgent
    planning_engine: CPSATPlanningEngine
    validator: ItineraryValidator
    explainer: AcceptedSummary


class CatalogGraph(LangGraphOrchestrator):
    def _save(self, run, step, value):
        if step == 'request_parser':
            run.mode = 'catalog_planning'
            run.notice = 'PostgreSQL catalog and configured language model'
        super()._save(run, step, value)

    async def solve(self, run, planning_input, current_date):
        # Supersede the handoff via the same artifact lifecycle as every node.
        self._save(run, 'planning_input_builder', planning_input)
        return (await self.run_turn(run.outputs['request_parser'], previous=run,
            workflow_id=run.state.request_id, current_date=current_date)).run


def get_graph_orchestrator(request: Request):
    settings = request.app.state.settings
    key = settings.openai_api_key or settings.llm_api_key
    model = settings.openai_model or settings.llm_model
    if (settings.llm_provider != 'openai' or not key or not key.get_secret_value().strip()
            or not model or model == 'mock-model'):
        raise HTTPException(503, 'Configure LLM_PROVIDER=openai, OPENAI_MODEL and OPENAI_API_KEY')
    if 'place_recommendation_enabled' in settings.model_fields_set and not settings.place_recommendation_enabled:
        raise HTTPException(503, 'Place recommendation is disabled')
    engine = request.app.state.database.engine
    if engine is None:
        raise HTTPException(503, 'PostgreSQL place catalog is not configured')
    catalog = BudgetCatalog(engine)
    providers = Providers(StructuredInput(), CatalogDestinationAgent(settings, catalog),
        DeterministicConstraintPlanner(), GoogleRecommendationAgent(settings, catalog=catalog),
        CPSATPlanningEngine(), ItineraryValidator(), AcceptedSummary())
    defaults = PlannerDefaults(activity_start='09:00', activity_end='20:00', min_activities=0,
        target_activities=2, max_activities=4, rest_minutes=60,
        meal_windows=[dict(type='dinner', start='17:30', end='19:30', duration_minutes=60, required=False)])
    return CatalogGraph(providers, defaults=defaults.model_dump(),
        clarification_policy=settings.build_clarification_policy(), require_destination_timezone=True,
        budget_agent=build_budget_agent(settings, catalog=catalog), score_weights=settings.score_aggregation_weights,
        place_score_ceiling=sum(settings.place_score_weights) + settings.place_score_must_visit_bonus,
        limits=GraphLimits(**{name: getattr(settings, 'graph_' + name) for name in GraphLimits.model_fields}))
