"""Contracts for read-only, ordered route estimates in chat."""
from typing import Literal
from pydantic import Field
from shared.contracts import Model
from ai.schemas.place_contracts import PlaceSelector

RouteMode = Literal['car', 'motorbike', 'bicycle', 'walking', 'public_transport']

class EstimateRouteArgs(Model):
    places: list[PlaceSelector] = Field(min_length=2, max_length=5)
    modes: list[RouteMode] = Field(min_length=1, max_length=4)

    @classmethod
    def model_validate(cls, value, *args, **kwargs):
        result = super().model_validate(value, *args, **kwargs)
        if len(set(result.modes)) != len(result.modes):
            raise ValueError('Route modes must be unique')
        return result

class RouteStop(Model):
    place_id: str
    name: str
    latitude: float | None
    longitude: float | None

class RouteLeg(Model):
    from_place_id: str
    to_place_id: str
    distance_m: int
    duration_minutes: int
    method: Literal['OSRM', 'HAVERSINE']
    geometry: list[list[float]] | None = None # GeoJSON [longitude, latitude]

class RouteOption(Model):
    mode: RouteMode
    distance_m: int
    duration_minutes: int
    estimated: bool
    legs: list[RouteLeg]

class EstimateRouteResult(Model):
    status: Literal['COMPLETED', 'NEEDS_INPUT', 'NEEDS_CHOICE', 'NOT_FOUND', 'FAILED']
    stops: list[RouteStop] = Field(default_factory=list)
    options: list[RouteOption] = Field(default_factory=list)
    message: str | None = None
    error_code: str | None = None
    choices: list[dict] = Field(default_factory=list)
