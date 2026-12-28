"""Validate schema-1 nested evidence without rewriting the published provenance."""
from typing import Annotated, Literal

from pydantic import Field, TypeAdapter, field_validator, model_validator

from .contracts import Model, NonEmpty, PositiveCount, PriceAmount, PriceStatus, PublishedRate, Unit


class TariffAudience(Model):
    """Who pays a tariff. Ages are inclusive; heights are lower inclusive, upper exclusive."""
    group: Literal["adult", "child", "everyone"]
    min_age: Annotated[int, Field(strict=True, ge=0, le=120)] | None = None
    max_age: Annotated[int, Field(strict=True, ge=0, le=120)] | None = None
    min_height_cm: Annotated[int, Field(strict=True, ge=0, le=250)] | None = None
    max_height_cm: Annotated[int, Field(strict=True, ge=0, le=250)] | None = None

    @model_validator(mode="after")
    def valid_bounds(self):
        ages, heights = (self.min_age, self.max_age), (self.min_height_cm, self.max_height_cm)
        if any(low is not None and high is not None and low > high for low, high in (ages, heights)):
            raise ValueError("Invalid tariff audience bounds")
        if self.group == "child" and all(value is None for value in (*ages, *heights)):
            raise ValueError("A child tariff needs an age or height limit")
        return self


class ConditionalTariff(Model):
    min_vnd: PriceAmount
    max_vnd: PriceAmount
    currency: Literal["VND"]
    unit: NonEmpty
    price_status: PriceStatus
    conditions: list[NonEmpty]
    source_urls: list[str] = Field(min_length=1)
    basis: NonEmpty | None = None
    service_scope: NonEmpty | None = None
    shared_cost_key: NonEmpty | None = None
    confidence_label: Literal["HIGH", "MEDIUM", "LOW"] | None = None
    audience: TariffAudience | None = None

    _valid_sources = field_validator("source_urls")(PublishedRate.valid_sources.__func__)

    @model_validator(mode="after")
    def valid_bounds(self):
        free = self.price_status in {PriceStatus.VERIFIED_FREE, PriceStatus.ESTIMATED_FREE}
        if (self.min_vnd > self.max_vnd or self.price_status == PriceStatus.UNKNOWN
                or (free and self.max_vnd != 0)
                or (self.max_vnd == 0 and not free and self.basis != "PUBLISHED_TARIFF")):
            raise ValueError("Invalid conditional tariff bounds or status")
        return self


class Calculation(Model):
    output_unit: Unit
    required_inputs: list[NonEmpty] = Field(min_length=1)
    guards: list[NonEmpty] = Field(min_length=1)
    source_urls: list[str] = Field(min_length=1)
    output_price_status: Literal["ESTIMATED"] = "ESTIMATED"
    scope: NonEmpty | None = None
    rounding: NonEmpty | None = None

    _valid_sources = field_validator("source_urls")(PublishedRate.valid_sources.__func__)

    def check_inputs(self, names):
        if not names <= set(self.required_inputs) or len(self.required_inputs) != len(set(self.required_inputs)):
            raise ValueError("Calculation is missing inputs or has duplicate inputs")


class Multiply(Calculation):
    operation: Literal["MULTIPLY"]
    quantity_input: NonEmpty
    rate_vnd: Annotated[PriceAmount, Field(gt=0)]

    @model_validator(mode="after")
    def valid_inputs(self):
        self.check_inputs({self.quantity_input, "ticket_kind", "eligible_audience", "tariff_confirmed"})
        return self


class Divide(Calculation):
    operation: Literal["DIVIDE"]
    divisor_input: NonEmpty
    amount_input: NonEmpty

    @model_validator(mode="after")
    def valid_inputs(self):
        self.check_inputs({self.divisor_input, self.amount_input, "route", "pier", "boat_capacity"})
        return self


class RiderTier(Model):
    min_riders: PositiveCount
    max_riders: PositiveCount
    boat_total_vnd: Annotated[PriceAmount, Field(gt=0)]


class DivideTier(Calculation):
    operation: Literal["DIVIDE_TIER_AMOUNT"]
    divisor_input: NonEmpty
    tiers: list[RiderTier] = Field(min_length=1)

    @model_validator(mode="after")
    def valid_inputs_and_tiers(self):
        self.check_inputs({self.divisor_input, "service_kind", "tariff_confirmed"})
        last = 0
        for tier in sorted(self.tiers, key=lambda item: item.min_riders):
            if not last < tier.min_riders <= tier.max_riders:
                raise ValueError("Invalid or overlapping rider tiers")
            last = tier.max_riders
        return self


TARIFFS = TypeAdapter(list[ConditionalTariff])
CALCULATION = TypeAdapter(Annotated[Multiply | Divide | DivideTier, Field(discriminator="operation")])
