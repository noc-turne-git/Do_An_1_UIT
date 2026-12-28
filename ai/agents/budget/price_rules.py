"""Reviewed facts about how a published price applies, kept as data instead of code.

``data/price_planning_rules.json`` holds shared tickets, access by boat, venue
exceptions and fare details that the catalog stores only as prose. Facts read from
one publication expire when the catalog record moves to another evidence version.
"""
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, model_validator

from .contracts import Count, Model, NonEmpty, PositiveCount, PriceAmount
from .price_validation import TariffAudience

PATH = Path(__file__).resolve().parents[3] / "data/price_planning_rules.json"
DayType = Literal["weekday", "weekend", "holiday"]
Age = Annotated[int, Field(strict=True, ge=0, le=17)]
Height = Annotated[int, Field(strict=True, ge=0, le=250)]


class ChildFare(Model):
    min_age: Age | None = None
    max_age: Age | None = None
    min_height_cm: Height | None = None
    max_height_cm: Height | None = None
    fare_vnd: PriceAmount

    @property
    def audience(self):
        return TariffAudience(group="child", **self.model_dump(exclude={"fare_vnd"}))


class LabelledAudience(Model):
    label: NonEmpty
    audience: TariffAudience


class DayFare(Model):
    day_type: DayType
    adult_min_vnd: PriceAmount
    adult_max_vnd: PriceAmount


class ProductRule(Model):
    """One ticket for several venues. It covers ``valid_days`` consecutive days."""
    valid_days: PositiveCount
    access: Literal["road", "boat"]
    child_fares: list[ChildFare] = Field(default_factory=list)


class PlaceRule(Model):
    block: Literal["unresolved_evidence", "restricted_access"] | None = None
    access: Literal["road", "boat"] | None = None
    standard_estimate: bool = False
    required_window: tuple[Count, Count] | None = None
    audiences: list[LabelledAudience] = Field(default_factory=list)
    day_fares: list[DayFare] = Field(default_factory=list)
    note: str | None = None

    def current(self, reviewed):
        """Drop facts that were read from another publication of the record."""
        return self if reviewed else self.model_copy(update={"block": None, "audiences": [], "day_fares": []})


class PriceRules(Model):
    schema_version: Literal[1]
    description: str
    evidence_version: NonEmpty
    boat_scopes: frozenset[str]
    cruise_min_visit_minutes: PositiveCount
    holidays: frozenset[date]
    products: dict[str, ProductRule]
    places: dict[str, PlaceRule]

    @model_validator(mode="after")
    def distinct_day_types(self):
        for rule in self.places.values():
            if len({fare.day_type for fare in rule.day_fares}) != len(rule.day_fares):
                raise ValueError("Each day type needs one fare")
        return self

    def reviewed(self, published):
        return published is not None and published.dataset_sha256 == self.evidence_version

    def place(self, place_id, published=None):
        return self.places.get(place_id, PlaceRule()).current(self.reviewed(published))

    def child_fares(self, product, published):
        rule = self.products.get(product)
        return rule.child_fares if rule and self.reviewed(published) else []

    def day_type(self, day):
        return "holiday" if day in self.holidays else "weekend" if day.isoweekday() >= 6 else "weekday"

    def needs_boat(self, place_id, *, scope=None, product=None, types=(), visit_minutes=None):
        """The venue is reached by water, and no source gives the sailing time."""
        if (access := self.places.get(place_id, PlaceRule()).access) is not None:
            return access == "boat"
        if product in self.products:
            return self.products[product].access == "boat"
        # A day cruise is the visit itself once its duration covers the sailing.
        short_cruise = scope == "shared_day_cruise" and (visit_minutes or 0) < self.cruise_min_visit_minutes
        return "island" in types or scope in self.boat_scopes or short_cruise


@lru_cache(maxsize=1)
def price_rules():
    return PriceRules.model_validate_json(PATH.read_text(encoding="utf-8"))
