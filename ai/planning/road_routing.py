"""Directed OSRM matrices with estimates for transfers of unknown availability."""
from collections import OrderedDict
from collections.abc import Mapping
from contextlib import nullcontext
from itertools import combinations
from ipaddress import ip_address
from math import ceil, isfinite
import re
from threading import Lock
from time import monotonic, sleep
from urllib.parse import urlsplit

import httpx

from ai.logging import log_execution
from ai.planning.routing_matrix import (
    MAX_MATRIX_VALUE, Coordinates, HaversineRoutingMatrix, RoutingMatrices,
    valid_coordinates, validate_routing_locations,
)
from shared.contracts import RoadRoutingProvenance, TravelMatrix
from shared.errors import ApplicationError
from shared.transport import TransportMode, transport_mode

DEFAULT_OSRM_URL = "https://router.project-osrm.org"
DEFAULT_WALKING_URL = "https://routing.openstreetmap.de/routed-foot"
DEFAULT_BICYCLE_URL = "https://routing.openstreetmap.de/routed-bike"
_NO_SEGMENT_INDEX = re.compile(r"Could not find a matching segment for coordinate (\d+)\.?")
_lock = Lock()
_next_start: dict[str, float] = {}
_cache: OrderedDict[tuple, tuple[float, dict]] = OrderedDict()


def _wait_for_slot(base_url: str, deadline: float) -> None:
    hostname = urlsplit(base_url).hostname
    try:
        if hostname == 'localhost' or ip_address(hostname or '').is_loopback:
            return  # Local Docker graphs do not share the public demo-server quota.
    except ValueError:
        pass
    # Share the public-service rate limit across workflows in this process.
    host = urlsplit(base_url).netloc
    with _lock:
        start = max(monotonic(), _next_start.get(host, 0))
        if start >= deadline:
            raise ApplicationError("road_routing_failed", "Road routing deadline exceeded", retryable=True)
        _next_start[host] = start + 1.05
    sleep(max(0, start - monotonic()))


class UnroutablePlace(ApplicationError):
    def __init__(self, place_id):
        self.place_id = place_id
        super().__init__("road_route_unavailable", f"Không có đường bộ gần {place_id}.")


class OSRMRoutingMatrix:
    def __init__(self, *, mode: str, base_url: str = DEFAULT_OSRM_URL,
                 walking_base_url: str = DEFAULT_WALKING_URL, bicycle_base_url: str = DEFAULT_BICYCLE_URL,
                 motorbike_base_url: str | None = None, timeout_seconds: float = 12,
                 client: httpx.Client | None = None):
        self.mode = transport_mode(mode)
        selected_url = {TransportMode.WALKING: walking_base_url, TransportMode.BICYCLE: bicycle_base_url,
                        TransportMode.MOTORBIKE: motorbike_base_url,
                        TransportMode.PUBLIC_TRANSPORT: None}.get(self.mode, base_url)
        self.estimator = HaversineRoutingMatrix(mode=mode)
        self.base_url = selected_url.rstrip("/") if selected_url else None
        self.timeout_seconds = timeout_seconds
        self.client = client
        self.provenance = None
        if self.base_url is None:
            return
        parsed_url = urlsplit(self.base_url)
        if (parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc
                or parsed_url.username or parsed_url.password or parsed_url.query or parsed_url.fragment):
            raise ValueError("OSRM requires an absolute HTTP(S) base URL without credentials, query or fragment")
        self.provenance = RoadRoutingProvenance(
            source_url=self.base_url,
            # OSRM's graph is selected when the server imports its Lua profile.
            network_mode=self.mode,
            daily_distance_limit_m=self.estimator.provenance.daily_distance_limit_m,
        )

    def _table(self, client, coordinates, sources, destinations, deadline):
        params = {"annotations": "duration,distance", "sources": ";".join(map(str, sources)),
                  "destinations": ";".join(map(str, destinations)),
                  "radiuses": ";".join(["500"] * len(coordinates))}
        if self.provenance.exclude:
            params["exclude"] = ",".join(self.provenance.exclude)
        key = (self.base_url, tuple(coordinates), tuple(params.items()))
        request_info = {"source_url": self.base_url, "coordinates": coordinates, "params": params}
        with _lock:
            cached = _cache.get(key)
            if cached and cached[0] > monotonic():
                _cache.move_to_end(key)
            else:
                cached = None
        if cached:
            log_execution(step="routing_matrix", event_type="routing.osrm.table", phase="cached",
                          input=request_info, output=cached[1])
            return key, cached[1], "Ok"
        _wait_for_slot(self.base_url, deadline)
        response = None
        try:
            coordinate_path = ";".join(coordinates)
            response = client.get(f"{self.base_url}/table/v1/{self.provenance.profile}/{coordinate_path}",
                                  params=params, timeout=min(self.timeout_seconds, max(.01, deadline - monotonic())))
            body = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            log_execution(step="routing_matrix", event_type="routing.osrm.table", phase="failed",
                          input=request_info, output={"body": response.text} if response is not None else None,
                          error=exc)
            outage = isinstance(exc, httpx.ConnectError) or (
                response is not None and (response.status_code == 429 or response.status_code >= 500)
            )
            code = "road_routing_failed" if outage else "road_routing_block_failed"
            raise ApplicationError(code, "Không tải được dữ liệu đường bộ.",
                                   retryable=True) from exc
        log_execution(step="routing_matrix", event_type="routing.osrm.table", phase="received",
                      input=request_info, output=body)
        code = body.get("code") if isinstance(body, dict) else None
        if (response.is_success and code == "Ok") or (
            response.status_code in (200, 400) and code in ("NoSegment", "NoTable", "NoRoute", "TooBig")
        ):
            return key, body, code
        error_code = "road_routing_failed" if (response.status_code == 429 or response.status_code >= 500) else "road_routing_block_failed"
        raise ApplicationError(error_code, f"OSRM Table unavailable (HTTP {response.status_code})",
                               retryable=True)

    def route_geometry(self, origin: Coordinates, destination: Coordinates):
        """Return OSRM's actual road geometry when this profile has a graph."""
        if self.base_url is None or not valid_coordinates(origin) or not valid_coordinates(destination):
            return None
        # Geometry is optional. Keep route lookup bounded so the estimate can
        # still return through the existing Haversine fallback promptly.
        route_timeout = min(self.timeout_seconds, 2.0)
        deadline = monotonic() + route_timeout
        coordinates = f"{origin[1]:.6f},{origin[0]:.6f};{destination[1]:.6f},{destination[0]:.6f}"
        try:
            _wait_for_slot(self.base_url, deadline)
        except ApplicationError:
            return None
        manager = nullcontext(self.client) if self.client is not None else httpx.Client(headers={"User-Agent": "TravelWeb/1.0"})
        with manager as client:
            try:
                response = client.get(f"{self.base_url}/route/v1/{self.provenance.profile}/{coordinates}",
                    params={"overview": "full", "geometries": "geojson", "steps": "false"},
                    timeout=min(route_timeout, max(.01, deadline - monotonic())))
                body = response.json()
            except (httpx.HTTPError, ValueError):
                return None
        routes = body.get("routes") if isinstance(body, dict) and body.get("code") == "Ok" else None
        geometry = routes[0].get("geometry") if isinstance(routes, list) and routes else None
        coordinates = geometry.get("coordinates") if isinstance(geometry, dict) else None
        if not isinstance(coordinates, list) or len(coordinates) < 2:
            return None
        if any(not isinstance(point, list) or len(point) < 2 or
               type(point[0]) not in (int, float) or not isfinite(point[0]) or abs(point[0]) > 180 or
               type(point[1]) not in (int, float) or not isfinite(point[1]) or abs(point[1]) > 90
               for point in coordinates):
            return None
        return coordinates

    def build(self, locations: Mapping[str, Coordinates]) -> RoutingMatrices:
        validate_routing_locations(locations, allow_invalid_coordinates=True)
        ids = sorted(locations)
        valid = {i: tuple(locations[pid]) for i, pid in enumerate(ids) if valid_coordinates(locations[pid])}
        available = list(valid)
        coordinates = {i: f"{lon:.6f},{lat:.6f}" for i, (lat, lon) in valid.items()}
        durations = [[None] * len(ids) for _ in ids]
        distances = [[None] * len(ids) for _ in ids]
        for i in available:
            durations[i][i] = distances[i][i] = 0
        snapped_failures, blocked_pairs, road_pairs = set(), set(), set()
        unresolved_pairs = set()
        deadline = monotonic() + 40
        service_available = True

        def block(client, source_ids, destination_ids):
            nonlocal service_available
            source_ids = [i for i in source_ids if i not in snapped_failures]
            destination_ids = [i for i in destination_ids if i not in snapped_failures]
            indices = list(dict.fromkeys([*source_ids, *destination_ids]))
            if not service_available or not source_ids or not destination_ids or len({coordinates[i] for i in indices}) < 2:
                return
            positions = {index: i for i, index in enumerate(indices)}
            try:
                key, body, code = self._table(client, [coordinates[i] for i in indices],
                                              [positions[i] for i in source_ids],
                                              [positions[i] for i in destination_ids], deadline)
            except ApplicationError as exc:
                service_available = exc.code != "road_routing_failed"
                log_execution(step="routing_matrix", event_type="routing.osrm.table", phase="unavailable", error=exc)
                return
            if code == "NoSegment":
                message = body.get("message")
                match = _NO_SEGMENT_INDEX.fullmatch(message) if isinstance(message, str) else None
                if match and len(match[1]) <= 3 and int(match[1]) < len(indices):
                    snapped_failures.add(indices[int(match[1])])
                    block(client, source_ids, destination_ids)
                    return
            if code != "Ok":
                if code in ("NoRoute", "NoTable"):
                    affected = {(i, j) for i in source_ids for j in destination_ids if valid[i] != valid[j]}
                    if len(source_ids) == len(destination_ids) == 1:
                        blocked_pairs.update(affected)
                        unresolved_pairs.difference_update(affected)
                    else:
                        unresolved_pairs.update(affected)
                # Narrow an aggregate error when the server gives no coordinate index.
                if len(source_ids) >= len(destination_ids) and len(source_ids) > 1:
                    middle = len(source_ids) // 2
                    block(client, source_ids[:middle], destination_ids)
                    block(client, source_ids[middle:], destination_ids)
                elif len(destination_ids) > 1:
                    middle = len(destination_ids) // 2
                    block(client, source_ids, destination_ids[:middle])
                    block(client, source_ids, destination_ids[middle:])
                elif code == "NoSegment":
                    log_execution(step="routing_matrix", event_type="routing.osrm.table", phase="unresolved",
                                  output={"from": ids[source_ids[0]], "to": ids[destination_ids[0]]})
                return

            usable = len(source_ids), len(destination_ids)
            time_table = _shaped_table(body.get("durations"), usable)
            distance_table = _shaped_table(body.get("distances"), usable)
            fallback_cells = body.get("fallback_speed_cells", [])
            if not isinstance(fallback_cells, list) or any(
                not isinstance(pair, list) or len(pair) != 2 or any(type(i) is not int for i in pair)
                for pair in fallback_cells
            ):
                return
            osrm_estimates = {tuple(pair) for pair in fallback_cells}
            cacheable = time_table is not None and distance_table is not None and not osrm_estimates
            for row, i in enumerate(source_ids):
                for col, j in enumerate(destination_ids):
                    seconds = time_table[row][col] if time_table is not None else _MISSING
                    meters = distance_table[row][col] if distance_table is not None else _MISSING
                    if (row, col) in osrm_estimates or seconds is None or meters is None:
                        if valid[i] != valid[j]:
                            blocked_pairs.add((i, j))
                            unresolved_pairs.discard((i, j))
                    elif _valid_value(seconds, 60) and _valid_value(meters, 1) and (i != j or seconds == meters == 0):
                        if valid[i] != valid[j]:
                            durations[i][j], distances[i][j] = ceil(seconds / 60), ceil(meters)
                            road_pairs.add((i, j))
                            unresolved_pairs.discard((i, j))
                    else:
                        cacheable = False
            if cacheable:
                with _lock:
                    _cache[key] = (monotonic() + 1800, body)
                    while len(_cache) > 128:
                        _cache.popitem(last=False)

        # A table request has at most 100 coordinates; larger pools use directed blocks.
        if self.provenance is not None and len(available) > 1:
            size = len(available) if len(available) <= 100 else 50
            groups = [available[i:i + size] for i in range(0, len(available), size)]
            manager = nullcontext(self.client) if self.client is not None else httpx.Client(headers={"User-Agent": "TravelWeb/1.0"})
            with manager as client:
                for sources in groups:
                    for destinations in groups:
                        block(client, sources, destinations)
        estimated_pairs = []
        for i, j in combinations(available, 2):
            unknown = [(a, b) for a, b in ((i, j), (j, i))
                       if durations[a][b] is None and (a, b) not in blocked_pairs
                       and (a, b) not in unresolved_pairs]
            if unknown:
                time, distance = self.estimator.estimate(valid[i], valid[j])
                for a, b in unknown:
                    durations[a][b], distances[a][b] = time, distance
                if time or distance:
                    estimated_pairs.extend(unknown)
        provenance = self.provenance if road_pairs else self.estimator.provenance
        if road_pairs and estimated_pairs:
            provenance = provenance.model_copy(update={"fallback": self.estimator.provenance})
        log_execution(step="routing_matrix", event_type="routing.matrix", phase="built", output={
            "mode": self.mode, "osrm_pairs": len(road_pairs), "estimated_pairs": len(estimated_pairs),
            "confirmed_no_route_pairs": len(blocked_pairs),
            "unresolved_pairs_after_no_route": len(unresolved_pairs),
            "unsnapped_ids": [ids[i] for i in sorted(snapped_failures)],
            "invalid_coordinates": [pid for i, pid in enumerate(ids) if i not in valid],
        })
        metadata = dict(locations=ids, mode=self.mode, provenance=provenance,
                        estimated_pairs=sorted(estimated_pairs) if road_pairs else [])
        return RoutingMatrices(
            time=TravelMatrix(unit="minutes", values=durations, **metadata),
            distance=TravelMatrix(unit="m", values=distances, **metadata),
        )


_MISSING = object()


def _shaped_table(table, shape):
    rows, columns = shape
    if isinstance(table, list) and len(table) == rows and all(
        isinstance(row, list) and len(row) == columns for row in table
    ):
        return table


def _valid_value(value, divisor):
    return type(value) in (int, float) and 0 <= value <= MAX_MATRIX_VALUE * divisor
