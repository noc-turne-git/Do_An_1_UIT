"""Turn-scoped operations on the accepted itinerary. Lasting conditions stay in TripRequest."""
from pydantic import Field, StrictBool, StrictInt, model_validator

from shared.contracts import Model, NonEmpty, ServiceTag, Taxonomy


class KeptPart(Model):
    """A whole day, one scheduled venue, or the hotel that must survive this edit."""
    day: StrictInt | None = Field(default=None, ge=1)
    place_reference: NonEmpty | None = None
    lodging: StrictBool = False
    keep_times: StrictBool = False

    @model_validator(mode="after")
    def one_target(self):
        if self.lodging and (self.day is not None or self.place_reference is not None or self.keep_times):
            raise ValueError("Keeping the lodging takes no day, place_reference or keep_times")
        if not self.lodging and self.day is None and self.place_reference is None:
            raise ValueError("A kept part needs a day, a place_reference or lodging=true")
        return self


class ReplacedPlace(Model):
    """Take one scheduled venue out and put another in its place on the same day."""
    place_reference: NonEmpty
    day: StrictInt | None = Field(default=None, ge=1)
    with_place_reference: NonEmpty | None = None
    with_taxonomy: Taxonomy | None = None
    with_service_tag: ServiceTag | None = None

    @model_validator(mode="after")
    def one_substitute(self):
        if self.with_place_reference is not None and (self.with_taxonomy or self.with_service_tag):
            raise ValueError("A named substitute cannot be combined with a substitute type")
        return self


class EditInstructions(Model):
    keep: list[KeptPart] = Field(default_factory=list, max_length=20)
    replace: list[ReplacedPlace] = Field(default_factory=list, max_length=20)
