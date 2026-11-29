"""Read the destination's place catalog from PostgreSQL."""
import asyncio
import re

from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from ai.agents.recommendation.contracts import GooglePlace, Taxonomy
from ai.planning.place_references import place_key
from shared.contracts import Location, OpeningHours, VisitDuration
from shared.errors import ApplicationError


class PlaceCatalog:
    def __init__(self, engine):
        self.engine = engine

    async def list_places(self, city, timezone):
        area_id = re.sub(r"[^a-z0-9]+", "_", place_key(city)).strip("_")
        return await asyncio.to_thread(self._list_places, area_id, timezone)

    def _list_places(self, area_id, timezone):
        try:
            with self.engine.connect() as connection:
                rows = connection.execute(text("""
                    SELECT place_id, google_place_id, name, types, primary_taxonomy, taxonomy_tags,
                           business_status, rating, user_rating_count, latitude, longitude, address,
                           opening_hours, visit_duration
                    FROM public.places
                    WHERE area_id = :area_id AND latitude IS NOT NULL AND longitude IS NOT NULL
                """), {"area_id": area_id}).mappings().all()
        except SQLAlchemyError:
            raise ApplicationError("places_db_unavailable", "Could not read the place catalog", retryable=True) from None

        places = []
        taxonomies = {tag.value for tag in Taxonomy}
        for row in rows:
            tags = tuple(tag for tag in row["taxonomy_tags"] or () if tag in taxonomies)
            primary = row["primary_taxonomy"]
            if primary not in taxonomies:
                primary = tags[0] if tags else Taxonomy.culture_history.value
            hours = None
            duration = None
            if row["opening_hours"] is not None:
                try:
                    hours = OpeningHours.model_validate(row["opening_hours"])
                except ValidationError:
                    pass
            if row["visit_duration"] is not None:
                try:
                    duration = VisitDuration.model_validate(row["visit_duration"])
                except ValidationError:
                    pass
            places.append(GooglePlace(
                place_id=row["place_id"], google_place_id=row["google_place_id"], name=row["name"],
                location=Location(latitude=row["latitude"], longitude=row["longitude"], address=row["address"]),
                types=tuple(row["types"] or ()), primary_type=primary, taxonomy_tags=tags or (primary,),
                business_status=row["business_status"],
                rating=float(row["rating"]) if row["rating"] is not None else None,
                user_rating_count=row["user_rating_count"],
                opening_hours=hours or OpeningHours(timezone=timezone, weekly_schedule=[], special_hours=[]),
                hours_known=hours is not None, always_open=False, price_level=None, visit_duration=duration,
            ))
        return places
