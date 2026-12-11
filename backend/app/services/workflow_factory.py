"""FastAPI dependency adapter for the independent AI package."""
from fastapi import Request
from ai.interface import build_orchestrator
from app.repositories.place_catalog import PlaceCatalog

def get_graph_orchestrator(request: Request):
    settings = request.app.state.settings
    catalog = None
    if settings.place_recommendation_enabled and request.app.state.database.engine is not None:
        catalog = PlaceCatalog(request.app.state.database.engine)
    return build_orchestrator(settings, place_catalog=catalog)


def get_mock_graph_orchestrator(request: Request):
    settings = request.app.state.settings.model_copy(update={"place_recommendation_enabled": False})
    return build_orchestrator(settings)
