"""Endpoint policy for planning inputs and itinerary boundaries."""

VIRTUAL_START = "__VIRTUAL_START__"
VIRTUAL_END = "__VIRTUAL_END__"
VIRTUAL_IDS = frozenset({VIRTUAL_START, VIRTUAL_END})
OPEN_ROUTE_WARNING = "Open endpoints have unknown travel time and distance. Route totals exclude these legs."
CABLE_CAR_NOTE = ("Đường bộ đến ga cáp treo. Thời gian tham quan đã gồm cáp treo hai chiều, "
                  "chưa gồm thời gian xếp hàng.")


def day_endpoints(day, hotel_nights, hotel_id=None):
    """Return endpoint IDs. None denotes a hotel still to be selected by the solver."""
    if 0 < hotel_nights and day.day <= hotel_nights + 1:
        start_default = end_default = hotel_id
    else:
        start_default, end_default = VIRTUAL_START, VIRTUAL_END
    return (
        day.start_location_id if day.start_location_id is not None else start_default,
        day.end_location_id if day.end_location_id is not None else end_default,
    )
