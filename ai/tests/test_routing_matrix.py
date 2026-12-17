import pytest
from pydantic import ValidationError

from ai.planning.routing_matrix import HaversineRoutingMatrix
from shared.contracts import TravelMatrix
from shared.errors import ApplicationError
from shared.planning_endpoints import VIRTUAL_START


def test_default_haversine_matrix_in_engine_units():
    provider = HaversineRoutingMatrix()
    result = provider.build({"nearby": (0, .001), "origin": (0, 0), "far": (0, .1), "colocated": (0, 0)})
    assert result.time.locations == result.distance.locations == ["colocated", "far", "nearby", "origin"]
    assert result.time.unit == "minutes" and result.distance.unit == "m"
    assert result.time.values == [[0, 29, 5, 0], [29, 0, 29, 29], [5, 29, 0, 5], [0, 29, 5, 0]]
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
        HaversineRoutingMatrix().build({"bad-id": coordinates})
    assert error.value.code == "invalid_routing_coordinates"


@pytest.mark.parametrize("options", [
    {"road_distance_factor": .9}, {"road_distance_factor": float("inf")},
    {"speed_kmh": 0}, {"speed_kmh": -1}, {"speed_kmh": float("nan")},
])
def test_invalid_routing_configuration(options):
    with pytest.raises(ValidationError):
        HaversineRoutingMatrix(**options)


def test_routes_that_exceed_engine_bounds_fail_without_clipping():
    provider = HaversineRoutingMatrix(speed_kmh=.000001)
    with pytest.raises(ApplicationError) as error:
        provider.build({"a": (0, 0), "b": (0, 1)})
    assert error.value.code == "routing_matrix_out_of_range"


@pytest.mark.parametrize("values", [[[0, 1], [0, 0]], [[0, 0], [1, 0]]])
def test_virtual_rows_and_columns_cannot_carry_route_evidence(values):
    with pytest.raises(ValidationError, match="Virtual endpoints"):
        TravelMatrix(locations=[VIRTUAL_START, "station"], values=values, mode="motorbike", unit="minutes")
    with pytest.raises(ApplicationError) as error:
        HaversineRoutingMatrix().build({VIRTUAL_START: (0, 0)})
    assert error.value.code == "invalid_routing_place_id"
