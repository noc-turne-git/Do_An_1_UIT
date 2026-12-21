"""Directed road-network matrices. Missing routes never become straight-line estimates."""
from collections import OrderedDict
from collections.abc import Mapping
from contextlib import nullcontext
import re
from math import ceil, isfinite
from threading import Lock
from time import monotonic, sleep
from urllib.parse import urlsplit

import httpx

from ai.logging import log_execution
from ai.planning.routing_matrix import (
    MAX_MATRIX_VALUE, Coordinates, RoutingMatrices, validate_routing_locations,
)
from shared.contracts import RoadRoutingProvenance, TravelMatrix
from shared.errors import ApplicationError
from shared.transport import TransportMode, transport_mode

DEFAULT_OSRM_URL = "https://router.project-osrm.org"
DEFAULT_WALKING_URL = "https://routing.openstreetmap.de/routed-foot"
DEFAULT_BICYCLE_URL = "https://routing.openstreetmap.de/routed-bike"
_lock = Lock()
_next_start: dict[str, float] = {}
_cache: OrderedDict[tuple, tuple[float, dict]] = OrderedDict()


def _wait_for_slot(base_url: str, deadline: float) -> None:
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
        if self.mode not in {TransportMode.CAR, TransportMode.MOTORBIKE, TransportMode.WALKING, TransportMode.BICYCLE}:
            raise ApplicationError("road_routing_unsupported_mode",
                                   "Chưa có dịch vụ định tuyến thực tế cho phương tiện này. "
                                   "Hãy chọn ô tô, xe máy, xe đạp hoặc đi bộ.")
        selected_url = {TransportMode.WALKING: walking_base_url, TransportMode.BICYCLE: bicycle_base_url,
                        TransportMode.MOTORBIKE: motorbike_base_url or base_url}.get(self.mode, base_url)
        self.base_url = selected_url.rstrip("/")
        parsed_url = urlsplit(self.base_url)
        if (parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc
                or parsed_url.username or parsed_url.password or parsed_url.query or parsed_url.fragment):
            raise ValueError("OSRM requires an absolute HTTP(S) base URL without credentials, query or fragment")
        self.timeout_seconds = timeout_seconds
        self.client = client
        self.provenance = RoadRoutingProvenance(
            source_url=self.base_url,
            # OSRM's graph is selected when the server imports its Lua profile.
            network_mode="car" if self.mode == TransportMode.MOTORBIKE and not motorbike_base_url else self.mode,
            daily_distance_limit_m=15_000 if self.mode == TransportMode.WALKING else None,
        )

    def _table(self, client, coordinates, sources, destinations, deadline, block_ids):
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
            return key, cached[1]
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
            raise ApplicationError("road_routing_failed", "Không tải được dữ liệu đường bộ. Hãy thử lập lịch lại.",
                                   retryable=True) from exc
        log_execution(step="routing_matrix", event_type="routing.osrm.table", phase="received",
                      input=request_info, output=body)
        if response.status_code == 429 or response.status_code >= 500:
            raise ApplicationError("road_routing_failed", "Dịch vụ đường bộ đang bận. Hãy thử lập lịch lại.", retryable=True)
        if isinstance(body, dict) and body.get("code") == "NoSegment":
            match = re.fullmatch(r"Could not find a matching segment for coordinate ([0-9]{1,3})",
                                 str(body.get("message")))
            if match and int(match[1]) < len(block_ids):
                raise UnroutablePlace(block_ids[int(match[1])])
        if not response.is_success or not isinstance(body, dict) or body.get("code") != "Ok":
            raise ApplicationError("road_route_unavailable", "Không tìm được tuyến đường bộ cho các địa điểm đã chọn.")
        if body.get("fallback_speed_cells"):
            raise ApplicationError("road_route_unavailable", "Routing returned straight-line fallback cells")
        return key, body

    def build(self, locations: Mapping[str, Coordinates]) -> RoutingMatrices:
        validate_routing_locations(locations)
        ids = sorted(locations)
        n = len(ids)
        durations = [[0] * n for _ in ids]
        distances = [[0] * n for _ in ids]
        deadline = monotonic() + 40
        # A table request has at most 100 coordinates; larger pools use directed blocks.
        block_size = n if n <= 100 else 50
        groups = [list(range(i, min(i + block_size, n))) for i in range(0, n, block_size or 1)] if n > 1 else []
        manager = nullcontext(self.client) if self.client is not None else httpx.Client(headers={"User-Agent": "TravelWeb/1.0"})
        with manager as client:
            for source_ids in groups:
                for destination_ids in groups:
                    indices = list(dict.fromkeys([*source_ids, *destination_ids]))
                    positions = {index: i for i, index in enumerate(indices)}
                    coordinates = [f"{locations[ids[i]][1]:.6f},{locations[ids[i]][0]:.6f}" for i in indices]
                    sources = [positions[i] for i in source_ids]
                    destinations = [positions[i] for i in destination_ids]
                    key, body = self._table(client, coordinates, sources, destinations, deadline,
                                            [ids[i] for i in indices])
                    values = {}
                    for field, divisor in (("durations", 60), ("distances", 1)):
                        table = body.get(field)
                        if (not isinstance(table, list) or len(table) != len(sources)
                                or any(not isinstance(row, list) or len(row) != len(destinations) for row in table)):
                            raise ApplicationError("road_routing_invalid_response", f"Invalid OSRM {field} dimensions")
                        converted = []
                        for i, row in enumerate(table):
                            converted_row = []
                            for j, value in enumerate(row):
                                if value is None:
                                    raise ApplicationError("road_route_unavailable",
                                        f"Không có đường bộ từ {ids[source_ids[i]]} đến {ids[destination_ids[j]]}.")
                                if (type(value) not in (int, float) or not isfinite(value) or value < 0
                                        or value / divisor > MAX_MATRIX_VALUE
                                        or source_ids[i] == destination_ids[j] and value != 0):
                                    raise ApplicationError("road_routing_invalid_response", f"Invalid OSRM {field} value")
                                converted_row.append(ceil(value / divisor))
                            converted.append(converted_row)
                        values[field] = converted
                    for i, source in enumerate(source_ids):
                        for j, destination in enumerate(destination_ids):
                            durations[source][destination] = values["durations"][i][j]
                            distances[source][destination] = values["distances"][i][j]
                    # Cache only complete, validated network responses.
                    with _lock:
                        _cache[key] = (monotonic() + 1800, body)
                        while len(_cache) > 128:
                            _cache.popitem(last=False)
        return RoutingMatrices(
            time=TravelMatrix(locations=ids, mode=self.mode, unit="minutes", values=durations, provenance=self.provenance),
            distance=TravelMatrix(locations=ids, mode=self.mode, unit="m", values=distances, provenance=self.provenance),
        )
