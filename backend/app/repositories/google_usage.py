"""PostgreSQL-backed counter shared by every backend worker."""
import asyncio
from datetime import timedelta

from sqlalchemy import text


class GoogleUsageCounter:
    def __init__(self, engine):
        self.engine = engine

    async def reserve(self, now, per_minute, per_month, trip_id, trip_limit):
        """Return monthly usage, None for minute saturation, 0 for month or -1 for trip saturation."""
        return await asyncio.to_thread(self._reserve, per_minute, per_month, trip_id, trip_limit)

    def _reserve(self, per_minute, per_month, trip_id, trip_limit):
        with self.engine.begin() as connection:
            connection.execute(text("SELECT pg_advisory_xact_lock(146800511)"))
            now, month = connection.execute(text("""
                SELECT statement_timestamp(),
                       date_trunc('month', statement_timestamp() AT TIME ZONE 'UTC')
                           AT TIME ZONE 'UTC'
                """)).one()
            cutoff = now - timedelta(minutes=1)
            connection.execute(text("""
                DELETE FROM google_maps_requests WHERE reserved_at < least(:month, :cutoff)
                """), {"month": month, "cutoff": cutoff})
            monthly, recent = connection.execute(text("""
                SELECT count(*) FILTER (WHERE reserved_at >= :month),
                       count(*) FILTER (WHERE reserved_at > :cutoff)
                FROM google_maps_requests
                """), {"month": month, "cutoff": cutoff}).one()
            if monthly >= per_month:
                return 0
            if recent >= per_minute:
                return None
            if trip_id:
                usage = connection.execute(text("""
                    SELECT used, request_limit FROM google_maps_trip_usage WHERE trip_id = :trip_id
                    """), {"trip_id": trip_id}).one_or_none()
                if usage and usage.used >= min(usage.request_limit, trip_limit):
                    return -1
                connection.execute(text("""
                    INSERT INTO google_maps_trip_usage (trip_id, used, request_limit)
                    VALUES (:trip_id, 1, :trip_limit)
                    ON CONFLICT (trip_id) DO UPDATE SET
                        used = google_maps_trip_usage.used + 1,
                        request_limit = least(google_maps_trip_usage.request_limit, excluded.request_limit)
                    """), {"trip_id": trip_id, "trip_limit": trip_limit})
            connection.execute(text("INSERT INTO google_maps_requests VALUES (:now)"), {"now": now})
            return monthly + 1
