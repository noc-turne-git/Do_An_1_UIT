"""Declared inputs for the planned standalone place cost tool."""
from pydantic import Field, StrictInt

from shared.contracts import Model, NonEmpty


class PlaceCost(Model):
    place_ids: list[NonEmpty] = Field(min_length=1)
    party_size: StrictInt = Field(ge=1)
