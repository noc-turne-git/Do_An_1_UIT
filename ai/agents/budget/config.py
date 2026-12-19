"""Agent C policy knobs, independent of graph configuration."""
from math import isfinite

from pydantic import Field, model_validator

from .contracts import BUDGET_GROUPS, Group, Model


class BudgetConfig(Model):
    base_weights: dict[Group, float] = Field(default_factory=lambda: {
        Group.FOOD: .30, Group.ACCOMMODATION: .35, Group.SIGHTSEEING: .25,
    })
    min_strategy_weight: float = Field(default=.25, gt=0, le=1)
    max_strategy_weight: float = Field(default=4, ge=1)
    price_batch_size: int = Field(default=12, ge=1, le=30)
    reference_limit: int = Field(default=8, ge=2, le=30)
    minimum_similarity: float = Field(default=.7, gt=0, le=1)
    minimum_references: int = Field(default=2, ge=1)
    max_estimated_price_vnd: int = Field(default=20_000_000, gt=0)
    snack_minutes: int = Field(default=20, gt=0)
    cafe_minutes: int = Field(default=30, gt=0)

    @model_validator(mode="after")
    def valid_config(self):
        if (not set(BUDGET_GROUPS) <= self.base_weights.keys()
                or any(not isfinite(w) or w < 0 for w in self.base_weights.values())
                or self.minimum_references > self.reference_limit):
            raise ValueError("Invalid budget weights or reference limits")
        return self
