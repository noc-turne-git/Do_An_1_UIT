import pytest
from pydantic import ValidationError

from ai.planning.routing_matrix import HaversineRoutingMatrix, routing_quality, with_open_endpoints
from shared.contracts import RoadRoutingProvenance, TravelMatrix
from shared.errors import ApplicationError
from shared.planning_endpoints import VIRTUAL_IDS, VIRTUAL_START


def test_motorbike_haversine_matrix_in_engine_units():
    provider = HaversineRoutingMatrix(mode="motorbike")
    result = provider.build({"nearby": (0, .001), "origin": (0, 0), "far": (0, .1), "colocated": (0, 0)})
    assert result.time.locations == result.distance.locations == ["colocated", "far", "nearby", "origin"]
    assert result.time.unit == "minutes" and result.distance.unit == "m"
    assert result.time.values == [[0, 29, 1, 0], [29, 0, 29, 29], [1, 29, 0, 1], [0, 29, 1, 0]]
    assert result.distance.values == [
        [0, 14_456, 145, 0], [14_456, 0, 14_311, 14_456], [145, 14_311, 0, 145], [0, 14_456, 145, 0],
    ]
    assert result.time.provenance == result.distance.provenance
    assert result.time.model_dump()["provenance"] == {
        "status": "ESTIMATED", "method": "HAVERSINE", "road_distance_factor": 1.3, "speed_kmh": 30,
    }
    assert TravelMatrix.model_validate_json(result.time.model_dump_json()) == result.time


def test_configured_factor_and_speed_across_antimeridian():
    result = HaversineRoutingMatrix(road_distance_factor=1.5, speed_kmh=60, mode="car").build(
        {"east": (0, 179.9), "west": (0, -179.9)}
    )
    assert result.time.mode == result.distance.mode == "car"
    assert result.distance.values == [[0, 33_359], [33_359, 0]]
    assert result.time.values == [[0, 34], [34, 0]]


@pytest.mark.parametrize("coordinates", [None, (1,), (None, 0), (91, 0), (1, -181), (float("nan"), 0),
                                         (1, float("inf")), (True, 1), ("1", 0)])
def test_invalid_coordinates_report_canonical_id(coordinates):
    with pytest.raises(ApplicationError, match="bad-id") as error:
        HaversineRoutingMatrix(mode="motorbike").build({"bad-id": coordinates})
    assert error.value.code == "invalid_routing_coordinates"


@pytest.mark.parametrize("options", [
    {"road_distance_factor": .9}, {"road_distance_factor": float("inf")},
    {"speed_kmh": 0}, {"speed_kmh": -1}, {"speed_kmh": float("nan")},
])
def test_invalid_routing_configuration(options):
    with pytest.raises(ValidationError):
        HaversineRoutingMatrix(mode="motorbike", **options)


def test_routes_that_exceed_engine_bounds_fail_without_clipping():
    provider = HaversineRoutingMatrix(mode="motorbike", speed_kmh=.000001)
    with pytest.raises(ApplicationError) as error:
        provider.build({"a": (0, 0), "b": (0, 1)})
    assert error.value.code == "routing_matrix_out_of_range"


@pytest.mark.parametrize("values", [[[0, 1], [0, 0]], [[0, 0], [1, 0]]])
def test_virtual_rows_and_columns_cannot_carry_route_evidence(values):
    with pytest.raises(ValidationError, match="Virtual endpoints"):
        TravelMatrix(locations=[VIRTUAL_START, "station"], values=values, mode="motorbike", unit="minutes")
    with pytest.raises(ApplicationError) as error:
        HaversineRoutingMatrix(mode="motorbike").build({VIRTUAL_START: (0, 0)})
    assert error.value.code == "invalid_routing_place_id"

@pytest.mark.parametrize("alias,mode,distance,minutes", [
    ("Đi bộ", "walking", 1335, 21),
    ("cycling", "bicycle", 1446, 8),
    ("Xe gắn máy", "motorbike", 1446, 3),
    ("Taxi", "car", 1557, 4),
    ("Xe buýt", "public_transport", 1668, 22),
])
def test_reference_profile_and_aliases(alias, mode, distance, minutes):
    result = HaversineRoutingMatrix(mode=alias).build({"a": (0, 0), "b": (0, .01), "c": (0, .01)})
    assert result.time.mode == result.distance.mode == mode
    assert result.distance.values[0][1] == distance
    assert result.time.values[0][1] == minutes
    assert result.time.values[1][2] == result.distance.values[1][2] == 0


@pytest.mark.parametrize("estimated,confidence", [(0, "HIGH"), (2, "MEDIUM"), (3, "LOW")])
def test_quality_counts_estimates_between_real_places(estimated, confidence):
    straight = HaversineRoutingMatrix(mode="car").build({"a": (11, 108), "b": (11.1, 108), "c": (11.2, 108)}).time
    assert routing_quality(straight).confidence == "LOW"
    pairs = [(0, 1), (1, 0), (0, 2)][:estimated]
    road = RoadRoutingProvenance(source_url="https://example.com", fallback=straight.provenance if pairs else None)
    matrix = TravelMatrix.model_validate(straight.model_dump() | {
        "provenance": road.model_dump(), "estimated_pairs": pairs})
    quality = routing_quality(with_open_endpoints(matrix, VIRTUAL_IDS))
    assert (quality.confidence, quality.network_pairs, quality.estimated_pairs) == (confidence, 6 - estimated, estimated)


def test_unsupported_transport_does_not_fall_back_to_motorbike():
    with pytest.raises(ApplicationError) as error:
        HaversineRoutingMatrix(mode="helicopter")
    assert error.value.code == "unsupported_transport_mode"


@pytest.mark.parametrize("coordinates", [((0, 180), (0, -180)), ((90, 0), (90, 150))])
def test_equivalent_coordinates_do_not_add_transit_auxiliary_time(coordinates):
    result = HaversineRoutingMatrix(mode="metro").build(dict(zip(("a", "b"), coordinates)))
    assert result.distance.values == result.time.values == [[0, 0], [0, 0]]
