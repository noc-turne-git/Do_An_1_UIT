"""Deterministic mock transportation. No online routing or missing-edge defaults."""
from math import asin, ceil, cos, radians, sin, sqrt

from shared.contracts import TravelMatrix
from ai.planning.constraints import VIRTUAL_IDS


def build_matrices(locations, configuration):
    ids = list(locations)
    speed = configuration["speed_kmh"]
    factor = configuration["road_factor"]
    if speed <= 0 or factor <= 0:
        raise ValueError("speed_kmh and road_factor must be positive")
    overrides = configuration.get("overrides", {})
    times, distances = [], []
    for origin in ids:
        trow, drow = [], []
        for destination in ids:
            if origin == destination or origin in VIRTUAL_IDS or destination in VIRTUAL_IDS:
                minutes, meters = 0, 0
            else:
                a, b = locations[origin], locations[destination]
                lat1, lon1, lat2, lon2 = map(radians, (*a, *b))
                hav = sin((lat2-lat1)/2)**2 + cos(lat1)*cos(lat2)*sin((lon2-lon1)/2)**2
                meters = ceil(6371000 * 2 * asin(min(1, sqrt(hav))) * factor)
                minutes = max(1, ceil(meters * 60 / (speed * 1000)))
                override = overrides.get(f"{origin}->{destination}")
                if override is not None:
                    if set(override) != {"minutes", "meters"}:
                        raise ValueError("Each directional override needs minutes and meters")
                    minutes, meters = override["minutes"], override["meters"]
            trow.append(minutes)
            drow.append(meters)
        times.append(trow)
        distances.append(drow)
    common = dict(locations=ids, mode=configuration["mode"])
    return TravelMatrix(**common, unit="minutes", values=times), TravelMatrix(**common, unit="m", values=distances)


def submatrix(matrix, ids):
    indices = {identifier: index for index, identifier in enumerate(matrix.locations)}
    if not set(ids) <= indices.keys():
        raise ValueError("Missing matrix locations")
    return TravelMatrix(locations=ids, mode=matrix.mode, unit=matrix.unit,
                        values=[[matrix.values[indices[a]][indices[b]] for b in ids] for a in ids])


def edge_cost(meters, cost_per_km):
    if cost_per_km is None:
        return None
    return (meters * cost_per_km + 999) // 1000
