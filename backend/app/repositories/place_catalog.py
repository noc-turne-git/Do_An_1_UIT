"""Read the destination's place catalog from PostgreSQL."""
import asyncio

from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from ai.agents.recommendation.contracts import GooglePlace, Taxonomy
from ai.agents.destination.catalog import area_key
from ai.planning.place_references import place_key
from shared.contracts import Location, OpeningHours, VisitDuration
from shared.errors import ApplicationError


PLACE_COLUMNS = """
    place_id, google_place_id, name, types, primary_taxonomy, taxonomy_tags,
    business_status, rating, user_rating_count, latitude, longitude, address,
    opening_hours, visit_duration
"""
VALID_LOCATION = "latitude BETWEEN -90 AND 90 AND longitude BETWEEN -180 AND 180"
AREA_FILTER = f"area_id = :area_id AND {VALID_LOCATION}"
CANDIDATE_FILTER = f"""
    SELECT {PLACE_COLUMNS}
    FROM public.places WHERE {AREA_FILTER}
      AND taxonomy_tags @> ARRAY[CAST(:taxonomy AS text)]
      AND business_status IS DISTINCT FROM 'CLOSED_PERMANENTLY'
      AND (rating IS NULL OR rating >= :min_rating)
      AND NOT (place_id = ANY(CAST(:excluded AS text[])))
      AND NOT (COALESCE(types, ARRAY[]::text[]) && CAST(:banned_types AS text[]))
      AND NOT (taxonomy_tags && CAST(:banned_types AS text[]))
"""
CANDIDATE_TIES = """
    (primary_taxonomy = :taxonomy) DESC NULLS LAST,
    rating DESC NULLS LAST, user_rating_count DESC NULLS LAST, place_id ASC
    LIMIT :candidate_limit
"""
FALLBACK_CANDIDATES = text(f"{CANDIDATE_FILTER} ORDER BY {CANDIDATE_TIES}")
_PUBLISHED_RATE = "price #> '{agent_c_budget,default_rate}'"
_PRICE_HINT = f"COALESCE(jsonb_typeof({_PUBLISHED_RATE}) = 'object' AND ({_PUBLISHED_RATE} ->> 'price_status') <> 'UNKNOWN', false)"
SUPPLEMENTAL_CANDIDATES = text(f"""
    SELECT hits.*, {_PRICE_HINT} AS price_record_present
    FROM (
        {CANDIDATE_FILTER.replace(f'SELECT {PLACE_COLUMNS}', f'SELECT {PLACE_COLUMNS}, price')}
        AND NOT (COALESCE(google_place_id, '') = ANY(CAST(:excluded AS text[])))
    ) AS hits
    ORDER BY
      CASE WHEN :prefer_price AND ({_PUBLISHED_RATE} ->> 'unit') = :comparison_unit
           AND jsonb_typeof({_PUBLISHED_RATE} -> 'max_vnd') = 'number'
           THEN ({_PUBLISHED_RATE} ->> 'max_vnd')::numeric <= :reference_vnd
           ELSE false END DESC NULLS LAST,
      CASE WHEN :prefer_price THEN {_PRICE_HINT} ELSE false END DESC,
      {CANDIDATE_TIES}
""")
SEMANTIC_CANDIDATES = {
    schema: text(f"""
        {CANDIDATE_FILTER}
        AND (embedding IS NULL OR embedding_model = :embedding_model)
        ORDER BY embedding OPERATOR({schema}.<=>) CAST(:query_embedding AS {schema}.vector)
                 ASC NULLS LAST, {CANDIDATE_TIES}
    """)
    for schema in ("public", "extensions")
}


class PlaceCatalog:
    def __init__(self, engine):
        self.engine = engine

    async def list_places(self, city, timezone):
        """Deprecated for recommendation. Retained for the DB inspection CLI."""
        rows = await self._query(text(f"SELECT {PLACE_COLUMNS} FROM public.places WHERE {AREA_FILTER}"),
                                 area_id=self._area_id(city))
        return self._places(rows, timezone)

    @staticmethod
    def _area_id(city):
        return area_key(city)

    async def list_areas(self):
        rows = await self._query(text(f"""
            SELECT DISTINCT area_id FROM public.places
            WHERE area_id IS NOT NULL AND {VALID_LOCATION}
              AND business_status IS DISTINCT FROM 'CLOSED_PERMANENTLY'
            ORDER BY area_id
        """))
        return [row["area_id"] for row in rows]

    async def embedding_status(self, city, model):
        rows = await self._query(text(f"""
            SELECT EXISTS (SELECT 1 FROM public.places WHERE {AREA_FILTER}) AS has_places,
                   EXISTS (SELECT 1 FROM public.places WHERE {AREA_FILTER}
                           AND embedding IS NOT NULL AND embedding_model = :model)
                   AND NOT EXISTS (SELECT 1 FROM public.places WHERE {AREA_FILTER}
                           AND embedding IS NOT NULL AND embedding_model IS DISTINCT FROM :model)
                   AS has_embeddings,
                   (SELECT n.nspname FROM pg_extension e JOIN pg_namespace n ON n.oid = e.extnamespace
                    WHERE e.extname = 'vector') AS vector_schema
        """), area_id=self._area_id(city), model=model)
        return rows[0]["has_places"], rows[0]["vector_schema"] if rows[0]["has_embeddings"] else None

    async def fetch_references(self, city, timezone, references):
        if not references:
            return []
        rows = await self._query(text(f"""
            SELECT {PLACE_COLUMNS}, {_PRICE_HINT} AS price_record_present FROM public.places WHERE {AREA_FILTER}
              AND (place_id = ANY(CAST(:ids AS text[])) OR google_place_id = ANY(CAST(:ids AS text[])) OR
                   btrim(regexp_replace(regexp_replace(
                       lower(translate(normalize(name, NFKD), 'Đđ', 'Dd')),
                       :combining_marks, '', 'g'), '[[:space:]]+', ' ', 'g'))
                   = ANY(CAST(:names AS text[])))
        """), area_id=self._area_id(city), ids=list(references),
            names=[place_key(ref) for ref in references], combining_marks="[\u0300-\u036f]")
        return self._places(rows, timezone)

    async def fetch_candidates_by_taxonomy(self, city, timezone, taxonomy, *, limit,
                                           excluded, banned_types, min_rating, embedding=None,
                                           embedding_model=None, vector_schema=None):
        params = dict(area_id=self._area_id(city), taxonomy=taxonomy, candidate_limit=limit,
                      excluded=sorted(excluded), banned_types=sorted(banned_types), min_rating=min_rating)
        statement = FALLBACK_CANDIDATES
        if embedding is not None:
            statement = SEMANTIC_CANDIDATES.get(vector_schema)
            if statement is None:
                raise ApplicationError("places_db_unavailable", "Unsupported pgvector schema")
            params.update(query_embedding=str(embedding), embedding_model=embedding_model)
        return self._places(await self._query(statement, **params), timezone)

    async def fetch_supplemental_candidates(self, city, timezone, taxonomy, *, limit,
                                            excluded, banned_types, min_rating, prefer_price,
                                            reference_vnd, comparison_unit):
        rows = await self._query(
            SUPPLEMENTAL_CANDIDATES, area_id=self._area_id(city), taxonomy=taxonomy, candidate_limit=limit,
            excluded=sorted(excluded), banned_types=sorted(banned_types), min_rating=min_rating,
            prefer_price=prefer_price, reference_vnd=reference_vnd, comparison_unit=comparison_unit,
        )
        return self._places(rows, timezone)

    async def _query(self, statement, **params):
        return await asyncio.to_thread(self._execute, statement, params)

    def _execute(self, statement, params):
        try:
            with self.engine.connect() as connection:
                return connection.execute(statement, params).mappings().all()
        except SQLAlchemyError:
            raise ApplicationError("places_db_unavailable", "Could not read the place catalog", retryable=True) from None

    @staticmethod
    def _places(rows, timezone):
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
                price_record_present=row.get("price_record_present", False),
            ))
        return places
