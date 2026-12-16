import json

import pytest

from ai.orchestration.destination_timezone import apply_destination_timezone
from ai.orchestration.request_parser import Change, ParserOutput, apply_changes
from shared.contracts import Region, TripRequest
from shared.errors import ApplicationError
from test_destination_resolution import request


@pytest.mark.parametrize(("saved_timezone", "expected", "source"), [
    ("Asia/Tokyo", "Asia/Tokyo", "user"),
    (None, "Asia/Ho_Chi_Minh", "inferred"),
])
def test_timezone_for_handoff(saved_timezone, expected, source):
    data = request("EXPLICIT")
    data["trip"]["timezone"] = saved_timezone
    data["meta"]["field_sources"]["trip.timezone"] = "user"
    original = TripRequest.model_validate(data)
    updated = apply_destination_timezone(original, Region(city="Đà Lạt"))
    assert updated.trip.timezone == expected
    assert updated.meta.field_sources["trip.timezone"] == source
    assert original.trip.timezone == saved_timezone
    assert updated.trip.start_date == original.trip.start_date


@pytest.mark.parametrize("saved_timezone", ["Asia/Tokyo", None])
def test_invalid_timezone_from_parser_does_not_enter_trip_request(saved_timezone):
    data = request("EXPLICIT")
    data["trip"]["timezone"] = saved_timezone
    parsed = apply_changes(TripRequest.model_validate(data), ParserOutput(summary="Timezone edit", changes=[
        Change(path="trip.timezone", value_json=json.dumps("Asia/Invalid"), decision="SPECIFIED")]))
    updated = apply_destination_timezone(parsed, Region(city="Đà Lạt"))
    assert updated.trip.timezone == (saved_timezone or "Asia/Ho_Chi_Minh")


def test_unknown_region_cannot_receive_vietnam_timezone_by_default():
    data = request("EXPLICIT")
    data["trip"]["timezone"] = None
    with pytest.raises(ApplicationError) as caught:
        apply_destination_timezone(TripRequest.model_validate(data), Region(city="Paris"))
    assert caught.value.code == "place_timezone_required"
