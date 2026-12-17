"""Build offline route estimates from canonical IDs and geographic coordinates."""

from collections.abc import Mapping
from dataclasses import dataclass
from itertools import combinations
from math import asin, ceil, cos, isfinite, radians, sin, sqrt
from typing import Protocol

from shared.contracts import EstimatedRoutingProvenance, TravelMatrix
from shared.errors import ApplicationError
from shared.planning_endpoints import VIRTUAL_IDS

EARTH_RADIUS_METERS = 6_371_008.8
MIN_TRAVEL_MINUTES = 5
MAX_MATRIX_VALUE = 2**31 - 1  # TravelMatrix uses the shared Minutes integer bounds for both units.

Coordinates = tuple[float, float]  # latitude, longitude in degrees


@dataclass(frozen=True)
class RoutingMatrices:
    time: TravelMatrix
    distance: TravelMatrix


class RoutingMatrixProvider(Protocol):
    def build(self, locations: Mapping[str, Coordinates]) -> RoutingMatrices: ...


def with_open_endpoints(matrix: TravelMatrix, endpoint_ids: set[str]) -> TravelMatrix:
    """Extend the solver matrix with zero model costs for open boundaries."""
    extra = sorted((endpoint_ids & VIRTUAL_IDS) - set(matrix.locations))
    if not extra:
        return matrix
    n = len(matrix.locations) + len(extra)
    return TravelMatrix(
        locations=[*matrix.locations, *extra], mode=matrix.mode, unit=matrix.unit,
        provenance=matrix.provenance,
        values=[row + [0] * len(extra) for row in matrix.values] + [[0] * n for _ in extra],
    )


def _haversine_meters(origin: Coordinates, destination: Coordinates) -> float:
    latitude, longitude = origin
    next_latitude, next_longitude = destination
    delta_lat = radians(next_latitude - latitude)
    delta_lon = radians(next_longitude - longitude)
    haversine = sin(delta_lat / 2)**2 + (
        cos(radians(latitude)) * cos(radians(next_latitude)) * sin(delta_lon / 2)**2
    )
    return 2 * EARTH_RADIUS_METERS * asin(sqrt(min(1.0, haversine)))


def _valid_coordinate(value: object, limit: int) -> bool:
    return type(value) in (int, float) and -limit <= value <= limit


class HaversineRoutingMatrix:
    def __init__(self, *, road_distance_factor: float = 1.3, speed_kmh: float = 30, mode: str = "motorbike"):
        self.provenance = EstimatedRoutingProvenance(road_distance_factor=road_distance_factor, speed_kmh=speed_kmh)
        if not isinstance(mode, str) or not mode.strip():
            raise ValueError("Routing mode must be a non-empty string")
        self.mode = mode

    def build(self, locations: Mapping[str, Coordinates]) -> RoutingMatrices:
        for place_id, coordinates in locations.items():
            if not isinstance(place_id, str) or not place_id.strip() or place_id in VIRTUAL_IDS:
                raise ApplicationError("invalid_routing_place_id", "Routing requires a non-empty canonical place_id")
            if not isinstance(coordinates, (tuple, list)) or len(coordinates) != 2 or not (
                _valid_coordinate(coordinates[0], 90) and _valid_coordinate(coordinates[1], 180)
            ):
                raise ApplicationError("invalid_routing_coordinates", f"Invalid latitude or longitude for {place_id}")
        ids = sorted(locations)
        distances = [[0] * len(ids) for _ in ids]
        times = [[0] * len(ids) for _ in ids]
        for i, j in combinations(range(len(ids)), 2):
            origin, destination = locations[ids[i]], locations[ids[j]]
            if tuple(origin) == tuple(destination):
                continue
            meters = _haversine_meters(origin, destination) * self.provenance.road_distance_factor
            minutes = (meters * 0.06) / self.provenance.speed_kmh
            if any(not isfinite(value) or value > MAX_MATRIX_VALUE for value in (meters, minutes)):
                raise ApplicationError(
                    "routing_matrix_out_of_range", f"Route exceeds matrix bounds for {ids[i]} and {ids[j]}"
                )
            distances[i][j] = distances[j][i] = ceil(meters)
            times[i][j] = times[j][i] = max(MIN_TRAVEL_MINUTES, ceil(minutes))
        return RoutingMatrices(
            time=TravelMatrix(locations=ids, mode=self.mode, unit="minutes", values=times, provenance=self.provenance),
            distance=TravelMatrix(locations=ids, mode=self.mode, unit="m", values=distances, provenance=self.provenance),
        )
