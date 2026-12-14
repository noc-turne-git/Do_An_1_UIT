"""Read-only Agent C projection of the existing PostgreSQL place catalog."""
from sqlalchemy import text

from ai.agents.budget.contracts import CatalogPrice
from app.repositories.place_catalog import PlaceCatalog


class BudgetCatalog(PlaceCatalog):
    async def fetch_prices(self, place_ids, *, taxonomies=None):
        if not place_ids:
            return []
        taxonomy_filter = ""
        params = {"ids": sorted(set(place_ids))}
        if taxonomies is not None:
            taxonomy_filter = """
                AND taxonomy_tags && CAST(:taxonomies AS text[])
                AND business_status IS DISTINCT FROM 'CLOSED_PERMANENTLY'
            """
            params["taxonomies"] = sorted(set(taxonomies))
        rows = await self._query(text(f"""
            SELECT place_id, name, area_id, primary_taxonomy, category,
                   COALESCE(types, ARRAY[]::text[]) AS types,
                   COALESCE(taxonomy_tags, ARRAY[]::text[]) AS taxonomy_tags, price,
                   embedding::text AS embedding, embedding_model
            FROM public.places
            WHERE place_id = ANY(CAST(:ids AS text[])) {taxonomy_filter}
            ORDER BY place_id
        """), **params)
        return [CatalogPrice.model_validate(row) for row in rows]
