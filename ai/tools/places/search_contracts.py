"""Declared inputs for the planned standalone catalog search tool."""
from shared.contracts import Model, NonEmpty


class SearchPlaces(Model):
    query: NonEmpty
    area: str | None = None
