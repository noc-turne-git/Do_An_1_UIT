"""Exercise the catalog SQL against an explicitly selected local test database."""
import asyncio
import os

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url

from app.db.session import postgres_url
from app.repositories.place_catalog import PlaceCatalog


@pytest.mark.postgres
def test_catalog_filters_and_limits_group_queries(monkeypatch):
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to a dedicated local PostgreSQL test database")
    parsed = make_url(url)
    assert parsed.host in {"localhost", "127.0.0.1", "::1"} and "test" in (parsed.database or "").lower()
    engine = create_engine(postgres_url(url))
    try:
        with engine.connect() as connection, connection.begin() as transaction:
            assert not inspect(connection).has_table("places", schema="public")
            connection.execute(text("""
                CREATE TABLE public.places (
                    place_id text PRIMARY KEY, google_place_id text, name text, types text[],
                    primary_taxonomy text, taxonomy_tags text[], business_status text,
                    rating real, user_rating_count int, latitude real, longitude real,
                    address text, opening_hours jsonb, visit_duration jsonb, price jsonb, area_id text,
                    embedding real[], embedding_model text
                )
            """))
            connection.execute(text("""
                INSERT INTO public.places
                    (place_id, name, types, primary_taxonomy, taxonomy_tags, business_status,
                     rating, user_rating_count, latitude, longitude, area_id)
                VALUES
                    ('shared', 'Shared', NULL, 'museum', '{museum,photo_spot}', NULL, 4.8, 20, 12, 108, 'da_lat'),
                    ('backup', 'Backup', NULL, 'museum', '{museum}', NULL, 4, 20, 12, 108, 'da_lat'),
                    ('photo', 'Photo', NULL, 'photo_spot', '{photo_spot}', NULL, NULL, 20, 12, 108, 'da_lat'),
                    ('closed', 'Closed', NULL, 'museum', '{museum}', 'CLOSED_PERMANENTLY', 5, 20, 12, 108, 'da_lat'),
                    ('low', 'Low', NULL, 'museum', '{museum}', NULL, 2.5, 20, 12, 108, 'da_lat'),
                    ('avoid', 'Đồi Thông', NULL, 'museum', '{museum}', NULL, 5, 20, 12, 108, 'da_lat'),
                    ('banned', 'Banned', '{casino}', 'museum', '{museum}', NULL, 5, 20, 12, 108, 'da_lat'),
                    ('other', 'Other', NULL, 'museum', '{museum}', NULL, 5, 20, 12, 108, 'other_area'),
                    ('no_geo', 'No geo', NULL, 'museum', '{museum}', NULL, 5, 20, NULL, 108, 'da_lat')
            """))
            catalog = PlaceCatalog(engine)

            async def query(statement, **params):
                return connection.execute(statement, params).mappings().all()

            monkeypatch.setattr(catalog, "_query", query)

            async def search():
                city, timezone = "Đà Lạt", "Asia/Ho_Chi_Minh"
                assert await catalog.embedding_status(city, "example-model") == (True, None)
                refs = await catalog.fetch_references(city, timezone, ["doi thong", "backup"])
                assert {p.place_id for p in refs} == {"avoid", "backup"}
                params = {"excluded": {"avoid"}, "banned_types": {"casino"}, "min_rating": 3.0}
                museum = await catalog.fetch_candidates_by_taxonomy(city, timezone, "museum", limit=1, **params)
                assert [p.place_id for p in museum] == ["shared"]
                all_museums = await catalog.fetch_candidates_by_taxonomy(city, timezone, "museum", limit=9, **params)
                assert [p.place_id for p in all_museums] == ["shared", "backup"]
                params["excluded"].update(p.place_id for p in museum)
                photos = await catalog.fetch_candidates_by_taxonomy(city, timezone, "photo_spot", limit=3, **params)
                assert [p.place_id for p in photos] == ["photo"]

            asyncio.run(search())
            transaction.rollback()
    finally:
        engine.dispose()
