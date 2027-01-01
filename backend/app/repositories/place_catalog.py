"""Read the destination's place catalog from PostgreSQL."""
import asyncio

from pydantic import ValidationError
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import load_only

from ai.agents.budget.hotel_prices import read_hotel_rate
from ai.agents.recommendation.contracts import GooglePlace
from ai.agents.destination.catalog import AREA_CITIES, PROVINCES, area_key
from ai.planning.place_references import PLACE_ALIASES, place_key, reference_keys
from app.db.models import PlaceRecord
from shared.contracts import Location, OpeningHours, VisitDuration
from shared.errors import ApplicationError
from shared.planning_endpoints import VIRTUAL_IDS
from shared.experience_types import ExperienceType
from shared.meal_services import MEAL_SERVICES
from shared.taxonomy import CANONICAL_IDS, DINING, SERVICE_TYPES, ServiceTag

from .hotel_catalog import HOTEL_CANDIDATES, hotel_stay_evidence, planning_hotel


EXPERIENCE_TYPES = frozenset(kind.value for kind in ExperienceType)
PLACE_COLUMNS = """
    place_id, google_place_id, name, types, primary_taxonomy, taxonomy_tags,
    business_status, rating, user_rating_count, latitude, longitude, address,
    routing_latitude, routing_longitude, routing_label,
    opening_hours, visit_duration, opening_hours_verified, last_verified_at, supported_meals, dish_types,
    experience_type,
    price #>> '{agent_c_budget,default_rate,service_scope}' AS service_scope
"""
VALID_LOCATION = "latitude BETWEEN -90 AND 90 AND longitude BETWEEN -180 AND 180"
ACTIVITY_FILTER = """primary_taxonomy IS DISTINCT FROM 'hotel'
    AND NOT COALESCE(taxonomy_tags @> ARRAY['hotel']::text[], false)"""
AREA_FILTER = f"area_id = :area_id AND {VALID_LOCATION} AND {ACTIVITY_FILTER}"
HOTEL_AREA_FILTER = f"""area_id = :area_id AND {VALID_LOCATION}
    AND category = 'hotel' AND primary_taxonomy = 'hotel' AND business_status = 'OPERATIONAL'"""
# The curated feed also publishes cafes as restaurant|food with this explicit
# venue label at the start of the description. Names and similarity are not evidence.
CAFE_LABEL = "quán cà phê "
ELIGIBLE_FILTER = """business_status IS DISTINCT FROM 'CLOSED_PERMANENTLY'
      AND (rating IS NULL OR rating >= :min_rating)
      AND NOT (place_id = ANY(CAST(:excluded AS text[])))
      AND NOT (COALESCE(types, ARRAY[]::text[]) && CAST(:banned_types AS text[]))
      AND NOT (taxonomy_tags && CAST(:banned_types AS text[]))"""
CANDIDATE_FILTER = f"""
    SELECT {PLACE_COLUMNS}, description, accessibility_notes, reservation_required
    FROM public.places WHERE {AREA_FILTER}
      AND (taxonomy_tags @> ARRAY[CAST(:taxonomy AS text)]
           OR types && CAST(:service_types AS text[])
           OR (:taxonomy = 'cafe' AND lower(ltrim(description)) LIKE '{CAFE_LABEL}%'))
      AND {ELIGIBLE_FILTER}
"""
ACTIVITY_SUPPLY = text(f"""
    SELECT primary_taxonomy, experience_type, count(*) AS places
    FROM public.places WHERE {AREA_FILTER} AND {ELIGIBLE_FILTER}
      AND business_status IS DISTINCT FROM 'CLOSED_TEMPORARILY'
      AND primary_taxonomy = ANY(CAST(:taxonomies AS text[]))
    GROUP BY primary_taxonomy, experience_type
""")
CANDIDATE_TIES = """
    (primary_taxonomy = :taxonomy) DESC NULLS LAST,
    rating DESC NULLS LAST, user_rating_count DESC NULLS LAST, place_id ASC
    LIMIT :candidate_limit
"""
# A small retrieval window must still include venues with documented meal times.
SERVICE_PRIORITY = "(place_id = ANY(CAST(:reviewed_ids AS text[]))) DESC"
FALLBACK_CANDIDATES = text(f"{CANDIDATE_FILTER} ORDER BY {SERVICE_PRIORITY}, {CANDIDATE_TIES}")
NORMALIZED_NAME = """btrim(regexp_replace(regexp_replace(
    lower(translate(normalize(name, NFKD), 'Đđ', 'Dd')),
    :combining_marks, '', 'g'), '[[:space:]]+', ' ', 'g'))"""
COMBINING_MARKS = "[\u0300-\u036f]"
PUBLIC_PLACES = """FROM public.places WHERE source IS DISTINCT FROM 'mock'
    AND place_id <> ALL(CAST(:virtual_ids AS text[]))"""
PUBLIC_IDENTITIES = f"""SELECT place_id, name, area_id, address, google_place_id AS external_id
    {PUBLIC_PLACES}"""


DISTANCE_KM = """6371 * 2 * asin(sqrt(least(1.0,
                    power(sin(radians(latitude - :latitude) / 2), 2)
                    + cos(radians(:latitude)) * cos(radians(latitude))
                    * power(sin(radians(longitude - :longitude) / 2), 2)
                )))"""


def get_public_place(session, place_id):
    row = session.get(PlaceRecord, place_id)
    return row if row is not None and row.source != "mock" else None


# Public projections shared by Map, Explore, area menus and their search index.
# Explicit columns keep embeddings and other internal catalog data off this read path.
MAP_CATALOG_PROJECTIONS = {
    'areas': ('place_id', 'area_id'),
    'index': ('place_id', 'area_id', 'name', 'address', 'latitude', 'longitude',
              'primary_taxonomy', 'category', 'taxonomy_tags', 'types'),
    'map': ('place_id', 'name', 'area_id', 'category', 'primary_taxonomy', 'taxonomy_tags',
            'types', 'latitude', 'longitude', 'routing_latitude', 'routing_longitude',
            'routing_label', 'address', 'rating', 'user_rating_count', 'photos',
            'opening_hours', 'opening_hours_verified', 'price', 'source'),
}


def read_map_catalog(session, *, projection='map', area_ids=(), limit=250, offset=0):
    columns = MAP_CATALOG_PROJECTIONS[projection]
    query = select(*(getattr(PlaceRecord, name) for name in columns)).where(
        PlaceRecord.source.is_distinct_from('mock'),
        PlaceRecord.business_status.is_distinct_from('CLOSED_PERMANENTLY'))
    if area_ids:
        query = query.where(PlaceRecord.area_id.in_(area_ids))
    rows = session.execute(query.order_by(PlaceRecord.place_id).limit(limit).offset(offset)).mappings()
    return [dict(row) for row in rows]


def get_public_places(session, place_ids):
    return session.scalars(select(PlaceRecord).where(
        PlaceRecord.place_id.in_(place_ids), PlaceRecord.source.is_distinct_from("mock"),
        PlaceRecord.place_id.not_in(VIRTUAL_IDS),
    )).all()


def lookup_place_identity_batch(session, keys, *, limit):
    names, areas = zip(*keys)
    normalized = [place_key(name) for name in names]
    # Normalize each visible name once for all stops, including partial matches.
    rows = session.execute(text(f"""
        WITH requested AS (
            SELECT * FROM unnest(CAST(:names AS text[]), CAST(:areas AS text[]), CAST(:aliases AS text[]))
                WITH ORDINALITY AS r(normalized_name, area, alias_id, ordinal)
        ), catalog AS MATERIALIZED (
            SELECT place_id, name, area_id, address, google_place_id AS external_id,
                   {NORMALIZED_NAME} AS catalog_name
            {PUBLIC_PLACES} AND (EXISTS (SELECT 1 FROM requested WHERE area IS NULL)
                                 OR area_id IN (SELECT area FROM requested))
        )
        SELECT requested.ordinal, matched.*,
            CASE WHEN matched.place_id IS NULL THEN requested.area IS NULL OR EXISTS (
                SELECT 1 FROM catalog WHERE area_id = requested.area
            ) ELSE true END AS area_exists,
            CASE WHEN matched.place_id IS NULL THEN EXISTS (
                SELECT 1 FROM catalog WHERE (requested.area IS NULL OR area_id = requested.area)
                    AND strpos(catalog_name, requested.normalized_name) > 0
            ) ELSE false END AS partial
        FROM requested
        LEFT JOIN LATERAL (
            SELECT place_id, name, area_id, address, external_id FROM catalog
            WHERE (requested.area IS NULL OR area_id = requested.area)
                AND (catalog_name = requested.normalized_name OR place_id = requested.alias_id)
            ORDER BY place_id LIMIT :limit
        ) AS matched ON true
        ORDER BY requested.ordinal, matched.place_id
    """), {"names": normalized, "aliases": [PLACE_ALIASES.get(name) for name in normalized],
           "areas": list(areas), "limit": limit,
           "virtual_ids": sorted(VIRTUAL_IDS), "combining_marks": COMBINING_MARKS}).mappings().all()
    results = {}
    for row in rows:
        key = keys[row["ordinal"] - 1]
        identities, _, _ = results.setdefault(key, ([], row["area_exists"], row["partial"]))
        if row["place_id"] is not None:
            identities.append({key: row[key] for key in ("place_id", "name", "area_id", "address", "external_id")})
    return results


def lookup_place_identities(session, name, *, area_id, limit, saved_by=None):
    normalized = place_key(name)
    scope = ('AND EXISTS (SELECT 1 FROM public.saved_places s '
             'WHERE s.user_id = :saved_by AND s.place_id = places.place_id)') if saved_by is not None else ''
    return session.execute(text(f"""
        {PUBLIC_IDENTITIES} AND ({NORMALIZED_NAME} = :name OR place_id = :alias_id)
        AND (CAST(:area_id AS text) IS NULL OR area_id = :area_id)
        {scope}
        ORDER BY place_id LIMIT :limit
    """), {"name": normalized, "alias_id": PLACE_ALIASES.get(normalized), "combining_marks": COMBINING_MARKS,
           "area_id": area_id, "limit": limit, "virtual_ids": sorted(VIRTUAL_IDS), "saved_by": saved_by}).mappings().all()


def has_partial_place_name(session, name, *, area_id):
    # strpos treats every input character literally, including SQL wildcards.
    return bool(session.execute(text(f"""
        {PUBLIC_IDENTITIES} AND strpos({NORMALIZED_NAME}, :name) > 0
        AND (CAST(:area_id AS text) IS NULL OR area_id = :area_id)
        LIMIT 1
    """), {"name": place_key(name), "combining_marks": COMBINING_MARKS,
           "area_id": area_id, "virtual_ids": sorted(VIRTUAL_IDS)}).first())


def has_public_place_area(session, area_id):
    return bool(session.execute(text(f"""
        {PUBLIC_IDENTITIES} AND area_id = :area_id LIMIT 1
    """), {"area_id": area_id, "virtual_ids": sorted(VIRTUAL_IDS)}).first())


def fetch_place_identities(session, place_ids):
    if not place_ids:
        return []
    return session.execute(text(f"""
        {PUBLIC_IDENTITIES} AND place_id = ANY(CAST(:ids AS text[]))
    """), {"ids": list(place_ids), "virtual_ids": sorted(VIRTUAL_IDS)}).mappings().all()


def destination_candidates(session, area_ids, taxonomies, excluded_names, preferred_place_ids=()):
    """One query for all cities; retain variety before taking 15 candidates per city."""
    # Do not fetch large TOASTed photos to compare them with empty JSON literals.
    # Rank narrow rows first and load the public fields only for the shortlist.
    return session.execute(text(f"""
        WITH candidates AS (
            SELECT place_id, area_id, rating,
                row_number() OVER (PARTITION BY area_id, primary_taxonomy ORDER BY
                    (place_id = ANY(CAST(:favorites AS text[]))) DESC,
                    (CASE WHEN pg_column_size(photos) > 32 THEN true
                          ELSE photos IS NOT NULL AND photos NOT IN ('[]'::jsonb, '{{}}'::jsonb, 'null'::jsonb) END) DESC,
                    rating DESC NULLS LAST, user_rating_count DESC NULLS LAST, place_id) AS category_rank,
                (primary_taxonomy = ANY(CAST(:taxonomies AS text[]))
                    OR taxonomy_tags && CAST(:taxonomies AS text[])) AS interest_match
            {PUBLIC_PLACES}
              AND area_id = ANY(CAST(:areas AS text[])) AND {ACTIVITY_FILTER}
              AND COALESCE(business_status, '') NOT IN ('CLOSED_PERMANENTLY', 'CLOSED_TEMPORARILY')
              AND lower(name) <> ALL(CAST(:excluded AS text[]))
              AND place_id <> ALL(CAST(:excluded_ids AS text[]))
        ), ranked AS (
            SELECT *, row_number() OVER (PARTITION BY area_id ORDER BY
                interest_match DESC NULLS LAST, category_rank, rating DESC NULLS LAST, place_id) AS area_rank
            FROM candidates
        ), shortlist AS MATERIALIZED (
            SELECT place_id, area_rank FROM ranked WHERE area_rank <= 15
        )
        SELECT p.place_id, p.name, p.area_id, p.description, p.primary_taxonomy, p.address,
               p.rating, p.price, p.photos
        FROM shortlist s JOIN public.places p ON p.place_id = s.place_id
        ORDER BY p.area_id, s.area_rank
    """), {'areas': area_ids, 'taxonomies': taxonomies, 'excluded': [n.lower() for n in excluded_names],
           'excluded_ids': excluded_names, 'favorites': list(preferred_place_ids),
           'virtual_ids': sorted(VIRTUAL_IDS)}).mappings().all()


def discover_places(session, *, city=None, latitude=None, longitude=None, limit=8):
    """Return catalog places in the profile's area or within 30 km of a location."""
    columns = """place_id, name, area_id, primary_taxonomy, rating,
                 user_rating_count, latitude, longitude, address, photos"""
    available = f"""{VALID_LOCATION} AND {ACTIVITY_FILTER}
        AND source IS DISTINCT FROM 'mock'
        AND COALESCE(business_status, '') NOT IN ('CLOSED_PERMANENTLY', 'CLOSED_TEMPORARILY')"""
    if city:
        keys = [area_key(part) for part in [city, *city.split(',')]]
        area = next((key for key in keys if key in AREA_CITIES), None)
        if area:
            area_ids, label = [area], AREA_CITIES[area]
        else:
            area_ids = sorted({area for area, provinces in PROVINCES.items() if provinces.intersection(keys)})
            label = city
        if not area_ids:
            return label, []
        rows = session.execute(text(f"""
            SELECT {columns}, NULL::double precision AS distance_km FROM public.places
            WHERE {available} AND area_id = ANY(CAST(:area_ids AS text[]))
            ORDER BY rating DESC NULLS LAST, user_rating_count DESC NULLS LAST, place_id
            LIMIT :limit
        """), {"area_ids": area_ids, "limit": limit}).mappings().all()
        return label, rows
    rows = session.execute(text(f"""
        WITH nearby AS (
            SELECT {columns},
                {DISTANCE_KM} AS distance_km
            FROM public.places WHERE {available}
        )
        SELECT * FROM nearby WHERE distance_km <= 30
        ORDER BY distance_km, rating DESC NULLS LAST, place_id LIMIT :limit
    """), {"latitude": latitude, "longitude": longitude, "limit": limit}).mappings().all()
    return None, rows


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
_RATE_MIN = f"({_PUBLISHED_RATE} ->> 'min_vnd')::numeric"
_RATE_MAX = f"({_PUBLISHED_RATE} ->> 'max_vnd')::numeric"
# Venues for a shortage named by Agent C. A price range sets a floor, so free and
# cheap venues cannot fill a spending gap, and the dearest venue within the range comes
# first. Above the range they only rank lower.
GAP_CANDIDATES = text(f"""
    SELECT {PLACE_COLUMNS}, description, accessibility_notes, reservation_required,
           {_PRICE_HINT} AS price_record_present
    FROM public.places WHERE {AREA_FILTER}
      AND ((CAST(:meal AS text) IS NULL AND primary_taxonomy <> ALL(CAST(:dining AS text[])))
           OR CAST(:meal AS text) = ANY(supported_meals))
      AND business_status IS DISTINCT FROM 'CLOSED_PERMANENTLY'
      AND (rating IS NULL OR rating >= :min_rating)
      AND NOT (place_id = ANY(CAST(:excluded AS text[])))
      AND NOT (COALESCE(google_place_id, '') = ANY(CAST(:excluded AS text[])))
      AND NOT (COALESCE(types, ARRAY[]::text[]) && CAST(:banned_types AS text[]))
      AND NOT (taxonomy_tags && CAST(:banned_types AS text[]))
      AND (CAST(:lower AS numeric) IS NULL OR (
           {_PUBLISHED_RATE} ->> 'unit' = :comparison_unit AND {_RATE_MAX} >= CAST(:lower AS numeric)))
    ORDER BY {_PRICE_HINT} DESC,
      COALESCE({_RATE_MIN} <= CAST(:upper AS numeric), true) DESC,
      CASE WHEN CAST(:lower AS numeric) IS NOT NULL
           THEN LEAST({_RATE_MIN} + {_RATE_MAX}, 2 * CAST(:upper AS numeric)) END DESC NULLS LAST,
      (taxonomy_tags && CAST(:interests AS text[])) DESC,
      rating DESC NULLS LAST, user_rating_count DESC NULLS LAST, place_id
    LIMIT :candidate_limit
""")


def _compatible_models(model):
    # Same 1024-dimensional encoder reached through the old 9Router route or
    # through OpenRouter directly. Do not strip arbitrary provider prefixes.
    encoder = "nvidia/nemotron-3.5-embed-1b:free"
    aliases = [encoder, f"openrouter/{encoder}"]
    return aliases if model in aliases else [model]


def _with_distance(schema):
    distance = f"embedding OPERATOR({schema}.<=>) CAST(:query_embedding AS {schema}.vector)"
    return CANDIDATE_FILTER.replace("SELECT ", f"SELECT {distance} AS query_distance, ", 1)


SEMANTIC_CANDIDATES = {
    schema: text(f"""
        {_with_distance(schema)}
        AND (embedding IS NULL OR embedding_model = ANY(CAST(:embedding_models AS text[])))
        ORDER BY {SERVICE_PRIORITY}, query_distance ASC NULLS LAST, {CANDIDATE_TIES}
    """)
    for schema in ("public", "extensions")
}


# Cafes are stored as restaurants, so a dining search must tell them apart.
IS_CAFE = f"""(COALESCE(types && CAST(:cafe_types AS text[]), false)
    OR COALESCE(lower(ltrim(description)) LIKE '{CAFE_LABEL}%', false))"""
# Whole words only: "quận 1" must not match "quận 10".
SEARCH_TEXT = f"""(' ' || regexp_replace({NORMALIZED_NAME.replace("normalize(name,", "normalize(concat_ws(' | ', name, address),")},
    '[^a-z0-9]+', ' ', 'g') || ' ')"""
SEARCH_COLUMNS = (
    PlaceRecord.name, PlaceRecord.area_id, PlaceRecord.google_place_id, PlaceRecord.source, PlaceRecord.description,
    PlaceRecord.category, PlaceRecord.types, PlaceRecord.primary_taxonomy, PlaceRecord.taxonomy_tags,
    PlaceRecord.address, PlaceRecord.rating, PlaceRecord.user_rating_count, PlaceRecord.business_status,
    PlaceRecord.timezone, PlaceRecord.opening_hours, PlaceRecord.opening_hours_verified, PlaceRecord.price,
    PlaceRecord.last_verified_at, PlaceRecord.photos,
)


def search_public_places(session, *, area_id=None, categories=(), name_query=None, origin=None, radius_km=None,
                         min_rating=None, exclude_ids=(), embedding_model):
    """Return every catalog row that meets the hard filters. The caller ranks them."""
    params = {"models": _compatible_models(embedding_model)}
    query = select(PlaceRecord,
        text("(embedding IS NOT NULL AND embedding_model = ANY(CAST(:models AS text[]))) IS TRUE AS embedded"),
        text(f"{DISTANCE_KM if origin else 'CAST(NULL AS double precision)'} AS distance_km"),
    ).options(load_only(*SEARCH_COLUMNS)).where(
        text(VALID_LOCATION), PlaceRecord.source.is_distinct_from("mock"), PlaceRecord.place_id.not_in(VIRTUAL_IDS),
        PlaceRecord.business_status.is_distinct_from("CLOSED_PERMANENTLY"))
    if origin:
        params.update(latitude=origin[0], longitude=origin[1], radius_km=radius_km)
        query = query.where(text(f"{DISTANCE_KM} <= :radius_km"))
    if area_id is not None:
        query = query.where(PlaceRecord.area_id == area_id)
    if min_rating is not None:
        query = query.where(PlaceRecord.rating >= min_rating)
    if exclude_ids:
        query = query.where(PlaceRecord.place_id.not_in(exclude_ids))
    if categories:
        matches = ["taxonomy_tags && CAST(:tags AS text[])", "primary_taxonomy = ANY(CAST(:tags AS text[]))"]
        params.update(tags=[tag for tag in categories if tag in CANONICAL_IDS],
                      cafe_types=list(SERVICE_TYPES[ServiceTag.cafe]))
        if ServiceTag.cafe.value in categories:
            query = query.where(text(f"({' OR '.join([*matches, IS_CAFE])})"))
        else:
            query = query.where(text(f"({' OR '.join(matches)})"), text(f"NOT {IS_CAFE}"))
    elif not name_query:
        query = query.where(text(ACTIVITY_FILTER))  # Lodging needs an explicit category or name.
    if name_query:
        params.update(combining_marks=COMBINING_MARKS, name_query=f" {name_query} ")
        query = query.where(text(f"strpos({SEARCH_TEXT}, :name_query) > 0"))
    return session.execute(query.order_by(PlaceRecord.place_id), params).all()


def search_distances(session, place_ids, embedding, embedding_model):
    """Exact cosine distance for rows that already passed the filters."""
    schema = session.execute(text("""SELECT n.nspname FROM pg_extension e JOIN pg_namespace n
        ON n.oid = e.extnamespace WHERE e.extname = 'vector'""")).scalar()
    if schema not in SEMANTIC_CANDIDATES:
        return {}
    rows = session.execute(text(f"""
        SELECT place_id, embedding OPERATOR({schema}.<=>) CAST(:query AS {schema}.vector) AS distance
        FROM public.places WHERE place_id = ANY(CAST(:ids AS text[]))
            AND embedding IS NOT NULL AND embedding_model = ANY(CAST(:models AS text[]))
    """), {"query": str(embedding), "ids": list(place_ids), "models": _compatible_models(embedding_model)})
    return {row.place_id: row.distance for row in rows}


class PlaceCatalog:
    def __init__(self, engine):
        self.engine = engine

    async def list_places(self, city, timezone):
        """Deprecated for recommendation. Retained for the DB inspection CLI."""
        rows = await self._query(text(f"SELECT {PLACE_COLUMNS} FROM public.places WHERE {AREA_FILTER}"),
                                 area_id=self._area_id(city))
        return self._places(rows, timezone)

    async def fetch_hotel_candidates(self, city, *, excluded=()):
        """Return one-room offers; the caller supplies trip nights and travel matrices."""
        rows = await self._query(HOTEL_CANDIDATES, area_id=self._area_id(city), excluded=sorted(excluded))
        return [planning_hotel(row) for row in rows]

    async def fetch_hotel_offers(self, city, timezone, *, excluded, embedding=None, embedding_model=None,
                                 vector_schema=None):
        distance = "NULL::double precision"
        params = {"area_id": self._area_id(city), "excluded": sorted(excluded)}
        if embedding is not None:
            if vector_schema not in SEMANTIC_CANDIDATES:
                raise ApplicationError("places_db_unavailable", "Unsupported pgvector schema")
            distance = f"""CASE WHEN embedding_model = ANY(CAST(:embedding_models AS text[]))
                THEN embedding OPERATOR({vector_schema}.<=>) CAST(:query_embedding AS {vector_schema}.vector) END"""
            params.update(query_embedding=str(embedding), embedding_models=_compatible_models(embedding_model))
        rows = await self._query(text(f"""
            SELECT {PLACE_COLUMNS}, price, description, accessibility_notes, reservation_required,
                   {distance} AS hotel_distance,
                   ({_PRICE_HINT} OR COALESCE(jsonb_typeof(price -> 'hotel_budget') = 'object', false))
                       AS price_record_present
            FROM public.places WHERE {HOTEL_AREA_FILTER}
              AND NOT (place_id = ANY(CAST(:excluded AS text[])))
              AND NOT (COALESCE(google_place_id, '') = ANY(CAST(:excluded AS text[])))
            ORDER BY hotel_distance ASC NULLS LAST, place_id
        """), **params)
        return self._places(rows, timezone)

    @staticmethod
    def _area_id(city):
        return area_key(city)

    async def list_areas(self):
        rows = await self._query(text(f"""
            SELECT DISTINCT area_id FROM public.places
            WHERE area_id IS NOT NULL AND {VALID_LOCATION} AND {ACTIVITY_FILTER}
              AND business_status IS DISTINCT FROM 'CLOSED_PERMANENTLY'
            ORDER BY area_id
        """))
        return [row["area_id"] for row in rows]

    async def embedding_status(self, city, model, *, hotels=False):
        area_filter = HOTEL_AREA_FILTER if hotels else AREA_FILTER
        rows = await self._query(text(f"""
            SELECT EXISTS (SELECT 1 FROM public.places WHERE {area_filter}) AS has_places,
                   EXISTS (SELECT 1 FROM public.places WHERE {area_filter}
                           AND embedding IS NOT NULL AND embedding_model = ANY(CAST(:models AS text[])))
                   AND NOT EXISTS (SELECT 1 FROM public.places WHERE {area_filter}
                           AND embedding IS NOT NULL AND (embedding_model IS NULL OR
                               embedding_model <> ALL(CAST(:models AS text[]))))
                   AS has_embeddings,
                   (SELECT n.nspname FROM pg_extension e JOIN pg_namespace n ON n.oid = e.extnamespace
                    WHERE e.extname = 'vector') AS vector_schema
        """), area_id=self._area_id(city), models=_compatible_models(model))
        return rows[0]["has_places"], rows[0]["vector_schema"] if rows[0]["has_embeddings"] else None

    async def fetch_references(self, city, timezone, references, *, include_hotels=False):
        if not references:
            return []
        scope = f"(({AREA_FILTER}) OR ({HOTEL_AREA_FILTER}))" if include_hotels else AREA_FILTER
        hotel_fields = ", price" if include_hotels else ""
        rows = await self._query(text(f"""
            SELECT {PLACE_COLUMNS}, description, accessibility_notes, reservation_required,
                   {_PRICE_HINT} AS price_record_present {hotel_fields} FROM public.places WHERE {scope}
              AND (place_id = ANY(CAST(:ids AS text[])) OR google_place_id = ANY(CAST(:ids AS text[])) OR
                   {NORMALIZED_NAME} = ANY(CAST(:names AS text[])) OR EXISTS (
                       SELECT 1 FROM unnest(ARRAY[routing_label, split_part(routing_label, ',', 1)]) AS access(label)
                       WHERE btrim(regexp_replace(regexp_replace(
                           lower(translate(normalize(access.label, NFKD), 'Đđ', 'Dd')),
                           :combining_marks, '', 'g'), '[[:space:]]+', ' ', 'g'))
                       = ANY(CAST(:names AS text[]))))
        """), area_id=self._area_id(city), ids=sorted({*references, *reference_keys(references)}),
            names=[place_key(ref) for ref in references], combining_marks=COMBINING_MARKS)
        return self._places(rows, timezone)

    async def activity_supply(self, city, *, excluded, banned_types, min_rating):
        """Count usable sightseeing places as {taxonomy: {experience type or None: places}}."""
        rows = await self._query(
            ACTIVITY_SUPPLY, area_id=self._area_id(city), excluded=sorted(excluded), banned_types=sorted(banned_types),
            min_rating=min_rating, taxonomies=sorted(CANONICAL_IDS - {"hotel"} - {tag.value for tag in DINING}))
        supply = {}
        for row in rows:
            supply.setdefault(row["primary_taxonomy"], {})[row["experience_type"]] = row["places"]
        return supply

    async def fetch_candidates_by_taxonomy(self, city, timezone, taxonomy, *, limit,
                                           excluded, banned_types, min_rating, embedding=None,
                                           embedding_model=None, vector_schema=None):
        if (taxonomy not in CANONICAL_IDS and taxonomy not in SERVICE_TYPES) or taxonomy == "hotel":
            raise ApplicationError("invalid_catalog_taxonomy", f"Invalid activity taxonomy: {taxonomy}")
        params = dict(area_id=self._area_id(city), taxonomy=taxonomy, candidate_limit=limit,
                      service_types=list(SERVICE_TYPES.get(taxonomy, ())),
                      excluded=sorted(excluded), banned_types=sorted(banned_types), min_rating=min_rating)
        params["reviewed_ids"] = list(MEAL_SERVICES) if taxonomy in {"restaurant", "local_food"} else []
        statement = FALLBACK_CANDIDATES
        if embedding is not None:
            statement = SEMANTIC_CANDIDATES.get(vector_schema)
            if statement is None:
                raise ApplicationError("places_db_unavailable", "Unsupported pgvector schema")
            params.update(query_embedding=str(embedding), embedding_models=_compatible_models(embedding_model))
        return self._places(await self._query(statement, **params), timezone)

    async def fetch_supplemental_candidates(self, city, timezone, taxonomy, *, limit,
                                            excluded, banned_types, min_rating, prefer_price,
                                            reference_vnd, comparison_unit):
        if (taxonomy not in CANONICAL_IDS and taxonomy not in SERVICE_TYPES) or taxonomy == "hotel":
            raise ApplicationError("invalid_catalog_taxonomy", f"Invalid activity taxonomy: {taxonomy}")
        rows = await self._query(
            SUPPLEMENTAL_CANDIDATES, area_id=self._area_id(city), taxonomy=taxonomy, candidate_limit=limit,
            service_types=list(SERVICE_TYPES.get(taxonomy, ())),
            excluded=sorted(excluded), banned_types=sorted(banned_types), min_rating=min_rating,
            prefer_price=prefer_price, reference_vnd=reference_vnd, comparison_unit=comparison_unit,
        )
        return self._places(rows, timezone)

    async def fetch_gap_candidates(self, city, timezone, *, meal, interests, limit, excluded, banned_types,
                                   min_rating, price_range=None, comparison_unit=None):
        """Read visit venues, or eateries that serve ``meal``, for one shortage."""
        rows = await self._query(
            GAP_CANDIDATES, area_id=self._area_id(city), meal=meal, dining=sorted(tag.value for tag in DINING),
            interests=[getattr(tag, "value", tag) for tag in interests], candidate_limit=limit,
            excluded=sorted(excluded), banned_types=sorted(banned_types), min_rating=min_rating,
            lower=price_range.min if price_range else None, upper=price_range.max if price_range else None,
            comparison_unit=comparison_unit)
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
        for row in rows:
            tags = tuple(row["taxonomy_tags"] or ())
            primary = row["primary_taxonomy"]
            if primary not in CANONICAL_IDS or not set(tags) <= CANONICAL_IDS or primary not in tags:
                raise ApplicationError("invalid_catalog_taxonomy", f"Invalid taxonomy for {row['place_id']}")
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
            price_record_present = row.get("price_record_present", False)
            if primary == "hotel" and "agent_c_budget" not in (row.get("price") or {}):
                price_record_present = read_hotel_rate(row.get("price")) is not None
            distance = row.get("hotel_distance") if primary == "hotel" else row.get("query_distance")
            types = tuple(row["types"] or ())
            if (primary != "hotel" and (row.get("description") or "").lstrip().lower().startswith(CAFE_LABEL)
                    and ServiceTag.cafe not in types):
                types = (*types, ServiceTag.cafe.value)
            places.append(GooglePlace(
                place_id=row["place_id"], google_place_id=row["google_place_id"], name=row["name"],
                location=Location(latitude=row["latitude"], longitude=row["longitude"], address=row["address"],
                    road_access=dict(latitude=row["routing_latitude"], longitude=row["routing_longitude"],
                                     label=row["routing_label"],
                                     visit_includes_cable_car=bool(duration and duration.includes_cable_car)) if row.get("routing_latitude") is not None else None),
                types=types, primary_type=primary, taxonomy_tags=tags or (primary,),
                business_status=row["business_status"],
                rating=float(row["rating"]) if row["rating"] is not None else None,
                user_rating_count=row["user_rating_count"],
                opening_hours=hours or OpeningHours(timezone=timezone, weekly_schedule=[], special_hours=[]),
                supported_meals=tuple(row["supported_meals"]) if row.get("supported_meals") is not None else None,
                dish_types=tuple(row["dish_types"]) if row.get("dish_types") is not None else None,
                experience_type=(row["experience_type"] if row.get("experience_type") in EXPERIENCE_TYPES else None),
                service_scope=row.get("service_scope"),
                opening_hours_verified=bool(hours and (hours.weekly_schedule or hours.special_hours)
                                            and row.get("opening_hours_verified")),
                last_verified_at=row.get("last_verified_at"),
                hours_known=hours is not None, always_open=False, price_level=None, visit_duration=duration,
                price_record_present=price_record_present,
                hotel_stay=hotel_stay_evidence(row.get("price")) if primary == "hotel" else None,
                description=row.get("description"),
                semantic_relevance=max(0., min(1., 1. - distance)) if distance is not None else None,
                accessibility_notes=tuple(row.get("accessibility_notes") or ()),
                reservation_required=row.get("reservation_required"),
            ))
        return places
