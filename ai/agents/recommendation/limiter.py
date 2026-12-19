"""One reservation per outbound Google attempt."""
from dataclasses import dataclass
from datetime import datetime, timezone
import logging


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Reservation:
    allowed: bool
    monthly_count: int
    exhausted: bool = False


class GoogleLimiter:
    def __init__(self, counter, settings):
        self.counter = counter
        self.settings = settings

    async def acquire(self, trip_id=None, trip_limit=None):
        count = await self.counter.reserve(datetime.now(timezone.utc),
            self.settings.google_maps_rate_limit_per_minute,
            self.settings.google_maps_monthly_limit, trip_id, trip_limit)
        if count is not None and count == self.settings.google_maps_monthly_warning:
            logger.warning("Google Maps monthly usage reached %d", count)
        return Reservation(count is not None and count > 0, max(0, count or 0),
                           count in (-1, 0, self.settings.google_maps_monthly_limit))


@dataclass
class TripAllowance:
    limit: int
    trip_id: str | None = None
    used: int = 0
    exhausted: bool = False
    upstream_exhausted: bool = False
    shared_trip_limit: int | None = None

    async def acquire(self, limiter):
        if self.used >= self.limit or self.upstream_exhausted:
            self.exhausted = True
            return False
        reservation = await limiter.acquire(self.trip_id, self.shared_trip_limit or self.limit)
        self.upstream_exhausted = reservation.exhausted or not reservation.allowed
        self.exhausted |= self.upstream_exhausted
        if reservation.allowed:
            self.used += 1
            self.exhausted |= self.used == self.limit
        return reservation.allowed
