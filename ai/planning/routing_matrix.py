"""Build offline route estimates from canonical IDs and geographic coordinates."""

from collections.abc import Mapping
from dataclasses import dataclass
from itertools import combinations
from math import asin, ceil, cos, isfinite, radians, remainder, sin, sqrt
from typing import Protocol

from shared.contracts import EstimatedRoutingProvenance, RoutingLeg, RoutingQuality, TravelMatrix
from shared.errors import ApplicationError
from shared.planning_endpoints import VIRTUAL_IDS
from shared.transport import TransportMode, transport_mode

EARTH_RADIUS_METERS = 6_371_008.8
MAX_MATRIX_VALUE = 2**31 - 1  # TravelMatrix uses the shared Minutes integer bounds for both units.
WALKING_DISTANCE_LIMIT_M = 15_000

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
        provenance=matrix.provenance, estimated_pairs=matrix.estimated_pairs,
        values=[row + [0] * len(extra) for row in matrix.values] + [[0] * n for _ in extra],
    )


def _haversine_meters(origin: Coordinates, destination: Coordinates) -> float:
    latitude, longitude = origin
    next_latitude, next_longitude = destination
    delta_lat = radians(next_latitude - latitude)
    delta_lon = radians(remainder(next_longitude - longitude, 360))
    if delta_lat == 0 and (delta_lon == 0 or abs(latitude) == 90):
        return 0.0
    haversine = sin(delta_lat / 2)**2 + (
        cos(radians(latitude)) * cos(radians(next_latitude)) * sin(delta_lon / 2)**2
    )
    return 2 * EARTH_RADIUS_METERS * asin(sqrt(min(1.0, haversine)))


def _valid_coordinate(value: object, limit: int) -> bool:
    return type(value) in (int, float) and -limit <= value <= limit


def valid_coordinates(coordinates: object) -> bool:
    return isinstance(coordinates, (tuple, list)) and len(coordinates) == 2 and (
        _valid_coordinate(coordinates[0], 90) and _valid_coordinate(coordinates[1], 180)
    )


def validate_routing_locations(locations: Mapping[str, Coordinates], *, allow_invalid_coordinates=False) -> None:
    for place_id, coordinates in locations.items():
        if not isinstance(place_id, str) or not place_id.strip() or place_id in VIRTUAL_IDS:
            raise ApplicationError("invalid_routing_place_id", "Routing requires a non-empty canonical place_id")
        if not allow_invalid_coordinates and not valid_coordinates(coordinates):
            raise ApplicationError("invalid_routing_coordinates", f"Invalid latitude or longitude for {place_id}")


def itinerary_routing_legs(planning, days) -> list[RoutingLeg]:
    times, distances = planning.travel_time_matrix, planning.travel_distance_matrix
    provenance = distances.provenance
    if provenance is None:
        return []
    indices = {place_id: index for index, place_id in enumerate(distances.locations)}
    estimated = set(distances.estimated_pairs)
    legs = []
    for day in days:
        stops = [day.start_location_id, *(activity.place_id for activity in day.activities), day.end_location_id]
        for origin, destination in zip(stops, stops[1:]):
            if origin in VIRTUAL_IDS or destination in VIRTUAL_IDS or origin not in indices or destination not in indices:
                continue
            i, j = indices[origin], indices[destination]
            duration, distance = times.values[i][j], distances.values[i][j]
            if duration is None or distance is None:
                continue  # The validator separately rejects unavailable arcs.
            method = ("COLOCATED" if duration == distance == 0 else
                      "HAVERSINE" if (i, j) in estimated else provenance.method)
            legs.append(RoutingLeg(day=day.day, from_place_id=origin, to_place_id=destination,
                                   duration_minutes=duration, distance_m=distance, method=method))
    return legs


def routing_quality(matrix: TravelMatrix) -> RoutingQuality | None:
    """Summarize directed pairs between real, distinct places. Unknown provenance has no rating."""
    if matrix.provenance is None:
        return None
    real = [i for i, place_id in enumerate(matrix.locations) if place_id not in VIRTUAL_IDS]
    pairs = [(i, j) for i in real for j in real if i != j]
    unavailable = sum(matrix.values[i][j] is None for i, j in pairs)
    known = len(pairs) - unavailable
    estimated = known if matrix.provenance.method == "HAVERSINE" else len(matrix.estimated_pairs)
    confidence = "HIGH" if not estimated else "MEDIUM" if 2 * estimated < known else "LOW"
    return RoutingQuality(confidence=confidence, network_pairs=known - estimated, estimated_pairs=estimated,
                          unavailable_pairs=unavailable)


# Walking assumes at most 15 km of transfers (about 3 h 45 min at 4 km/h),
# leaving time for visits and rest. This is a planning policy, not a network limit.
ROUTING_PROFILES = {
    TransportMode.WALKING: EstimatedRoutingProvenance(
        speed_kmh=4, road_distance_factor=1.2, daily_distance_limit_m=WALKING_DISTANCE_LIMIT_M),
    TransportMode.BICYCLE: EstimatedRoutingProvenance(speed_kmh=12, road_distance_factor=1.3),
    TransportMode.MOTORBIKE: EstimatedRoutingProvenance(speed_kmh=30, road_distance_factor=1.3),
    TransportMode.CAR: EstimatedRoutingProvenance(speed_kmh=25, road_distance_factor=1.4),
    TransportMode.PUBLIC_TRANSPORT: EstimatedRoutingProvenance(
        speed_kmh=15, road_distance_factor=1.5, auxiliary_minutes=15),
}


class HaversineRoutingMatrix:
    def __init__(self, *, mode: str, profile: EstimatedRoutingProvenance | None = None,
                 road_distance_factor: float | None = None, speed_kmh: float | None = None):
        self.mode = transport_mode(mode)
        if self.mode is None:
            raise ApplicationError("unsupported_transport_mode", f"Unsupported routing mode: {mode}")
        values = (profile or ROUTING_PROFILES[self.mode]).model_dump()
        if road_distance_factor is not None:
            values["road_distance_factor"] = road_distance_factor
        if speed_kmh is not None:
            values["speed_kmh"] = speed_kmh
        self.provenance = EstimatedRoutingProvenance.model_validate(values)

    def estimate(self, origin: Coordinates, destination: Coordinates) -> tuple[int, int]:
        meters = _haversine_meters(origin, destination) * self.provenance.road_distance_factor
        if meters == 0:
            return 0, 0
        minutes = (meters * 0.06) / self.provenance.speed_kmh + self.provenance.auxiliary_minutes
        if any(not isfinite(value) or value > MAX_MATRIX_VALUE for value in (meters, minutes)):
            raise ApplicationError("routing_matrix_out_of_range", "Estimated route exceeds matrix bounds")
        return ceil(minutes), ceil(meters)

    def build(self, locations: Mapping[str, Coordinates]) -> RoutingMatrices:
        validate_routing_locations(locations)
        ids = sorted(locations)
        distances = [[0] * len(ids) for _ in ids]
        times = [[0] * len(ids) for _ in ids]
        for i, j in combinations(range(len(ids)), 2):
            minutes, meters = self.estimate(locations[ids[i]], locations[ids[j]])
            distances[i][j] = distances[j][i] = meters
            times[i][j] = times[j][i] = minutes
        return RoutingMatrices(
            time=TravelMatrix(locations=ids, mode=self.mode, unit="minutes", values=times, provenance=self.provenance),
            distance=TravelMatrix(locations=ids, mode=self.mode, unit="m", values=distances, provenance=self.provenance),
        )
