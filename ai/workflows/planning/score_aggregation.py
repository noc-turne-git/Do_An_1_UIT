"""Deterministic ranking of Agent B and C evidence within each compatible role."""
from collections import defaultdict
from math import fsum, isclose, isfinite
from typing import Annotated, Literal

from pydantic import Field, model_validator

from ai.agents.budget.contracts import Group, PriceStatus
from shared.contracts import Model


Score = Annotated[float, Field(ge=0, le=100)]


class ScoreWeights(Model):
    # Budget fit stays a diagnostic. The engine owns the spending trade-off.
    place_weight: float = Field(default=1., ge=0, le=1)
    budget_weight: float = Field(default=0., ge=0, le=1)

    @model_validator(mode="after")
    def validate_total(self):
        if fsum((self.place_weight, self.budget_weight)) != 1:
            raise ValueError("Final score weights must sum to 1")
        return self


class FinalRating(Model):
    role: str
    final_score: Score | None = None
    final_rank: int | None = Field(default=None, ge=1)
    final_status: Literal["SCORED", "INSUFFICIENT_DATA"] = "INSUFFICIENT_DATA"


class PlaceScores(Model):
    place_id: str
    group: Group
    normalized_place_score: Score | None
    ratings: list[FinalRating]


def normalize_place_score(score, ceiling):
    if score is None or not isfinite(score) or score < 0:
        return None
    if score > ceiling and not isclose(score, ceiling, rel_tol=1e-15):
        return None
    # Tolerate floating-point error at the formula's ceiling.
    return 100 * min(1, score / ceiling)


def aggregate_scores(places, ceiling, weights):
    ranked = defaultdict(list)
    results = []
    for place in sorted(places, key=lambda place: place.place_id):
        normalized = normalize_place_score(place.place_score, ceiling)
        ratings = []
        for rating in sorted(place.ratings, key=lambda rating: rating.role):
            final = FinalRating(role=rating.role)
            budget = rating.budget_score
            usable_price = place.price_status != PriceStatus.UNKNOWN
            if normalized is not None and weights.budget_weight == 0 and usable_price:
                final.final_score = normalized
                final.final_status = "SCORED"
                ranked[place.group, rating.role].append((place.place_id, final))
            elif (normalized is not None and budget is not None and 0 <= budget <= 100
                    and place.price_status != PriceStatus.UNKNOWN):
                score = fsum((weights.place_weight * normalized, weights.budget_weight * budget))
                final.final_score = min(100, score)
                final.final_status = "SCORED"
                ranked[place.group, rating.role].append((place.place_id, final))
            ratings.append(final)
        results.append(PlaceScores(place_id=place.place_id, group=place.group,
                                  normalized_place_score=normalized, ratings=ratings))
    for pool in ranked.values():
        pool.sort(key=lambda pair: (-pair[1].final_score, pair[0]))
        for rank, (_, final) in enumerate(pool, 1):
            final.final_rank = rank
    return results
