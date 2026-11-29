"""Resolve an already specified destination from the request."""
from shared.contracts import DestinationResult, Region
from shared.errors import ApplicationError


class ExplicitDestinationAgent:
    def __init__(self, unresolved=None):
        self.unresolved = unresolved

    async def select(self, request):
        destination = request.destination
        if destination.selection_intent != "EXPLICIT" or not destination.city:
            if self.unresolved is None:
                raise ApplicationError("place_destination_incomplete", "TripRequest requires an explicit destination city")
            return await self.unresolved.select(request)
        return DestinationResult(
            request_type="EXPLICIT",
            selected_region=Region(city=destination.city, province=destination.province,
                                   country=destination.country),
            selection_status="selected",
            selection_reason="Destination specified by the traveler",
            candidate_regions=[],
            missing_fields=[],
            selection_method="USER_EXPLICIT",
            destination_source="user",
        )
