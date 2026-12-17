"""FastAPI dependency adapter for the independent AI package."""
from fastapi import Request
from ai.interface import build_orchestrator
from app.repositories.budget_catalog import BudgetCatalog
from app.services.budget import build_budget_agent

def get_graph_orchestrator(request: Request):
    settings = request.app.state.settings
    catalog = None
    budget_agent = None
    if settings.place_recommendation_enabled and request.app.state.database.engine is not None:
        catalog = BudgetCatalog(request.app.state.database.engine)
        budget_agent = build_budget_agent(settings, catalog=catalog)
    return build_orchestrator(settings, place_catalog=catalog, budget_agent=budget_agent, execute_handoff=True)


def get_mock_graph_orchestrator(request: Request):
    settings = request.app.state.settings.model_copy(update={"place_recommendation_enabled": False})
    return build_orchestrator(settings)
