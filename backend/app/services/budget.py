"""Backend composition for standalone Agent C."""
from pathlib import Path

from ai.agents.budget.agent import BudgetAgent
from ai.agents.budget.prices import load_metadata
from app.repositories.budget_catalog import BudgetCatalog

METADATA_VERSION = "2026-12-11-v1"
METADATA_PATH = Path(__file__).resolve().parents[1] / "data" / f"agent_c_price_normalized_{METADATA_VERSION}.csv"


def build_budget_agent(settings, *, engine=None, catalog=None, config=None):
    if catalog is None:
        catalog = BudgetCatalog(engine)
    return BudgetAgent(settings, catalog, load_metadata(METADATA_PATH, METADATA_VERSION), config=config)

