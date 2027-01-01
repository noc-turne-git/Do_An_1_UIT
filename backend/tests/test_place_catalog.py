"""Exercise the catalog SQL against an explicitly selected local test database."""
import asyncio

import pytest
from sqlalchemy import text

from app.repositories.place_catalog import PlaceCatalog, _compatible_models


def test_catalog_model_alias_is_specific_to_the_migrated_encoder():
    encoder = "nvidia/nemotron-3.5-embed-1b:free"
    assert _compatible_models(encoder) == _compatible_models("openrouter/" + encoder) == [
        encoder, "openrouter/" + encoder]
    assert _compatible_models("openrouter/other") == ["openrouter/other"]
    assert _compatible_models("other/" + encoder) == ["other/" + encoder]


def test_cafe_service_search_uses_catalog_evidence_and_returns_vector_similarity():
    from shared.taxonomy import place_services

    catalog = PlaceCatalog(None)
    row = dict(place_id="p", google_place_id=None, name="Coffee Garden", types=["restaurant", "food"],
               primary_taxonomy="restaurant", taxonomy_tags=["restaurant"], business_status="OPERATIONAL",
               rating=4.5, user_rating_count=15, latitude=12., longitude=108., address="Đà Lạt",
               opening_hours=None, visit_duration=None, query_distance=.18)
    assert not place_services(catalog._places([row], "Asia/Ho_Chi_Minh")[0])
    from datetime import datetime, timezone
    checked = datetime.now(timezone.utc)
    verified = row | {"opening_hours_verified": True, "last_verified_at": checked,
                      "opening_hours": {"timezone": "Asia/Ho_Chi_Minh", "special_hours": [], "weekly_schedule": [
                          {"weekday": 1, "open": "08:00", "close": "11:00", "is_closed": False}]}}
    known, invalid = catalog._places([verified, verified | {"opening_hours": {}}], "Asia/Ho_Chi_Minh")
    assert known.opening_hours_verified and known.last_verified_at == checked
    assert not invalid.opening_hours_verified
    meal, unknown = catalog._places([row | {"supported_meals": ["lunch", "dinner"],
                                            "dish_types": ["chicken_rice"]}, row], "Asia/Ho_Chi_Minh")
    assert meal.supported_meals == ("lunch", "dinner") and meal.dish_types == ("chicken_rice",)
    assert unknown.supported_meals is None and unknown.dish_types is None

    async def query(statement, **params):
        assert params["service_types"] == ["cafe", "coffee_shop"]
        assert set(statement.compile().params) == set(params)
        assert "AS query_distance" in str(statement)
        return [row | {"description": "Quán cà phê trong vườn"}]

    catalog._query = query
    found, = asyncio.run(catalog.fetch_candidates_by_taxonomy(
        "Đà Lạt", "Asia/Ho_Chi_Minh", "cafe", limit=3, excluded=[], banned_types=[],
        min_rating=3, embedding=[1., 0.], embedding_model="test", vector_schema="public"))
    assert place_services(found) == ("cafe",)
    assert found.primary_type == "restaurant"
    assert found.semantic_relevance == pytest.approx(.82)


@pytest.mark.postgres
def test_catalog_filters_and_limits_group_queries(monkeypatch, database):
    engine = database.engine
    with engine.connect() as connection, connection.begin() as transaction:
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


@pytest.mark.postgres
def test_required_places_are_found_by_a_verified_alias(monkeypatch, database):
    with database.engine.connect() as connection, connection.begin() as transaction:
        connection.execute(text("""
            INSERT INTO public.places (place_id, name, primary_taxonomy, taxonomy_tags, latitude, longitude, area_id)
            VALUES ('curated-nha_trang-be36e430c0b9', 'Vinpearl Nha Trang', 'theme_park_entertainment',
                    '{theme_park_entertainment}', 12.21, 109.24, 'nha_trang')
        """))
        catalog = PlaceCatalog(database.engine)

        async def query(statement, **params):
            return connection.execute(statement, params).mappings().all()

        monkeypatch.setattr(catalog, "_query", query)
        for city, expected in (("Nha Trang", ["Vinpearl Nha Trang"]), ("Đà Lạt", [])):
            found = asyncio.run(catalog.fetch_references(city, "Asia/Ho_Chi_Minh", ["VinWonders Nha Trang"]))
            assert [place.name for place in found] == expected
        transaction.rollback()


@pytest.mark.postgres
def test_area_food_prices_read_only_open_dining_places_with_a_price(monkeypatch, database):
    from app.repositories.budget_catalog import BudgetCatalog

    with database.engine.connect() as connection, connection.begin() as transaction:
        connection.execute(text("""
            INSERT INTO public.places
                (place_id, name, primary_taxonomy, taxonomy_tags, business_status, area_id, source, price)
            VALUES
                ('food', 'Food', 'local_food', '{local_food}', NULL, 'da_lat', 'csv', '{"min": 1}'),
                ('closed', 'Closed', 'restaurant', '{restaurant}', 'CLOSED_PERMANENTLY', 'da_lat', 'csv', '{"min": 1}'),
                ('mock', 'Mock', 'restaurant', '{restaurant}', NULL, 'da_lat', 'mock', '{"min": 1}'),
                ('no_price', 'No price', 'restaurant', '{restaurant}', NULL, 'da_lat', 'csv', NULL),
                ('museum', 'Museum', 'museum', '{museum}', NULL, 'da_lat', 'csv', '{"min": 1}'),
                ('elsewhere', 'Elsewhere', 'restaurant', '{restaurant}', NULL, 'hue', 'csv', '{"min": 1}')
        """))
        catalog = BudgetCatalog(database.engine)

        async def query(statement, **params):
            return connection.execute(statement, params).mappings().all()

        monkeypatch.setattr(catalog, "_query", query)
        rows = asyncio.run(catalog.fetch_area_food_prices("da_lat"))
        assert [(row.place_id, row.embedding) for row in rows] == [("food", None)]
        transaction.rollback()


def test_area_food_query_binds_plain_taxonomy_values(monkeypatch):
    from app.repositories.budget_catalog import BudgetCatalog

    captured = {}

    async def query(self, statement, **params):
        captured.update(params)
        return []

    monkeypatch.setattr(BudgetCatalog, "_query", query)
    assert asyncio.run(BudgetCatalog(None).fetch_area_food_prices("ha_noi")) == []
    assert captured["area_id"] == "ha_noi"
    assert captured["taxonomies"] == ["local_food", "restaurant", "seafood_dining", "street_food"]
    assert all(type(value) is str for value in captured["taxonomies"])


@pytest.mark.parametrize('flag', [True, False])
def test_the_cable_car_flag_travels_from_the_visit_duration_to_the_road_access(flag):
    duration = dict(min_minutes=240, typical_minutes=240, max_minutes=240, source='estimated', confidence=.6, reason='x')
    row = dict.fromkeys(('google_place_id', 'address', 'business_status', 'rating', 'user_rating_count', 'opening_hours',
                         'price', 'types')) | dict(
        place_id='park', name='Park', latitude=16.0, longitude=108.0, primary_taxonomy='theme_park_entertainment',
        taxonomy_tags=['theme_park_entertainment'], routing_latitude=16.02, routing_longitude=108.03, routing_label='Ga cáp treo',
        visit_duration=duration | ({'includes_cable_car': True} if flag else {}))
    place, = PlaceCatalog._places([row], 'Asia/Ho_Chi_Minh')
    assert place.visit_duration.typical_minutes == 240
    assert place.location.road_access.visit_includes_cable_car is flag
