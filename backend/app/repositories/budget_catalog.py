"""Read-only Agent C projection of the existing PostgreSQL place catalog."""
from sqlalchemy import text

from ai.agents.budget.contracts import CatalogPrice
from ai.agents.recommendation.contracts import DINING
from app.repositories.place_catalog import PlaceCatalog


PRICE_PROJECTION = """
    SELECT place_id, name, area_id, primary_taxonomy, category,
           COALESCE(types, ARRAY[]::text[]) AS types,
           COALESCE(taxonomy_tags, ARRAY[]::text[]) AS taxonomy_tags, price,
           embedding::text AS embedding, embedding_model, updated_at
    FROM public.places
"""
REFERENCE_TAXONOMIES = """
    (primary_taxonomy = ANY(CAST(:taxonomies AS text[]))
     OR taxonomy_tags && CAST(:taxonomies AS text[]))
    AND business_status IS DISTINCT FROM 'CLOSED_PERMANENTLY'
"""


class BudgetCatalog(PlaceCatalog):
    async def fetch_prices(self, place_ids, *, taxonomies=None):
        if not place_ids:
            return []
        taxonomy_filter = ""
        params = {"ids": sorted(set(place_ids))}
        if taxonomies is not None:
            taxonomy_filter = f"AND {REFERENCE_TAXONOMIES}"
            params["taxonomies"] = sorted(set(taxonomies))
        rows = await self._query(text(f"""
            {PRICE_PROJECTION}
            WHERE place_id = ANY(CAST(:ids AS text[])) {taxonomy_filter}
            ORDER BY place_id
        """), **params)
        return [CatalogPrice.model_validate(row) for row in rows]

    async def fetch_area_food_prices(self, area_id):
        """Read dining prices of one area for a general meal estimate. Embeddings are not needed."""
        rows = await self._query(text("""
            SELECT place_id, name, area_id, primary_taxonomy, category,
                   COALESCE(types, ARRAY[]::text[]) AS types,
                   COALESCE(taxonomy_tags, ARRAY[]::text[]) AS taxonomy_tags, price
            FROM public.places
            WHERE area_id = :area_id AND source IS DISTINCT FROM 'mock'
              AND primary_taxonomy = ANY(CAST(:taxonomies AS text[]))
              AND business_status IS DISTINCT FROM 'CLOSED_PERMANENTLY'
              AND jsonb_typeof(price) = 'object'
            ORDER BY place_id
        """), area_id=area_id, taxonomies=sorted(getattr(item, "value", item) for item in DINING))
        return [CatalogPrice.model_validate(row) for row in rows]

    async def fetch_price_references(self, taxonomies, legacy_ids, *, exclude_ids):
        if not taxonomies:
            return []
        rows = await self._query(text(f"""
            {PRICE_PROJECTION}
            WHERE {REFERENCE_TAXONOMIES}
              AND NOT (place_id = ANY(CAST(:exclude_ids AS text[])))
              AND (jsonb_typeof(price -> 'agent_c_budget') = 'object'
                   OR place_id = ANY(CAST(:legacy_ids AS text[])))
            ORDER BY place_id
        """), taxonomies=sorted(taxonomies), legacy_ids=sorted(legacy_ids), exclude_ids=sorted(exclude_ids))
        return [CatalogPrice.model_validate(row) for row in rows]
