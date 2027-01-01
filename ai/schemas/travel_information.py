"""Read-only requests for sourced, current travel information."""
from datetime import date
from typing import Literal
from pydantic import Field, model_validator
from shared.contracts import Model
from ai.schemas.place_contracts import PlaceSelector


class TravelInformationArgs(Model):
    kind: Literal['weather', 'web_search']
    city: str | None = Field(default=None, min_length=1, max_length=256,
        description='weather only. Must be null for web_search; write the location in query.')
    country_code: str | None = Field(default=None, pattern='^[A-Z]{2}$',
        description='weather only. Must be null for web_search, including for places in Vietnam.')
    place: PlaceSelector | None = Field(default=None,
        description='weather only. Must be null for web_search; write the venue name in query.')
    start_date: date | None = Field(default=None,
        description='weather only. Must be null for web_search; write the dates in query.')
    end_date: date | None = Field(default=None,
        description='weather only. Must be null for web_search; write the dates in query.')
    query: str | None = Field(default=None, min_length=1, max_length=1000,
        description='web_search only: standalone query with location, dates and qualifiers. Must be null for weather.')
    response_mode: Literal['brief_weather', 'compose'] = 'compose'

    @model_validator(mode='after')
    def compatible_fields(self):
        if self.response_mode == 'brief_weather' and (
                self.kind != 'weather' or self.start_date != self.end_date):
            raise ValueError('brief_weather requires weather for exactly one day')
        if self.kind == 'weather':
            if (self.city is None) == (self.place is None):
                raise ValueError('weather requires exactly one city or place')
            if self.start_date is None or self.end_date is None or self.end_date < self.start_date:
                raise ValueError('weather requires an ordered explicit date range')
            if self.query is not None:
                raise ValueError('query belongs to web_search')
        elif not self.query or any(v is not None for v in (self.city, self.country_code, self.place, self.start_date, self.end_date)):
            raise ValueError('web_search requires only query')
        return self


class TravelInformationResult(Model):
    status: Literal['COMPLETED', 'FAILED', 'NEEDS_INPUT']
    facts: dict = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    error_code: str | None = None
    message: str | None = None
    validation_error: dict | None = None
    response_mode: Literal['brief_weather', 'compose'] = 'compose'

    @model_validator(mode='after')
    def sourced(self):
        if self.status == 'COMPLETED' and not self.facts.get('sources'):
            raise ValueError('Completed information requires sources')
        if self.response_mode == 'brief_weather' and (
                self.status != 'COMPLETED' or len(self.facts.get('daily', [])) != 1):
            raise ValueError('brief_weather requires a completed one-day forecast')
        return self
