"""Exercise hotel bundle validation, PostgreSQL import and engine input mapping."""
import asyncio
from contextlib import asynccontextmanager, contextmanager
from copy import deepcopy
import os
from types import SimpleNamespace

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text

from ai.planning.engine import CPSATPlanningEngine
from ai.planning.mock_data import RunOptions, build_input, load_mock
from ai.planning.validator import ItineraryValidator
from app.repositories.hotel_catalog import planning_hotel
from app.repositories.place_catalog import PlaceCatalog
from scripts.embed_places import backfill, hotel_embedding_snapshot
from scripts.import_hotels import ROOT, apply_dataset, postgres_url, validate_dataset


@pytest.fixture(scope="module")
def dataset():
    return validate_dataset()


def test_rejects_invalid_offer_metadata(dataset):
    row = deepcopy(next(iter(dataset.places.values())))
    budget = row["price"]["hotel_budget"]
    budget["unit"] = "VND_PER_PERSON"
    with pytest.raises(ValueError, match="room-night"):
        planning_hotel(row)
    budget["unit"] = "VND_PER_ROOM_NIGHT"
    budget["planning_defaults"]["breakfast_included"] = True
    with pytest.raises(ValueError, match="breakfast inclusion"):
        planning_hotel(row)


@pytest.mark.postgres
def test_hotel_import_readback_and_rollback(dataset, monkeypatch):
    from alembic.config import Config
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from alembic.script import ScriptDirectory

    url = os.environ.get("HOTEL_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set HOTEL_TEST_DATABASE_URL to an empty isolated local PostgreSQL database")
    parsed = postgres_url(url)
    assert parsed.host in {"localhost", "127.0.0.1", "::1"}
    assert "test" in (parsed.database or "").lower()
    engine = create_engine(parsed)
    try:
        with engine.connect() as conn, conn.begin() as txn:
            assert not inspect(conn).get_table_names(schema="public")
            sql_dir = ROOT / "backend/alembic/sql"
            baseline = (sql_dir / "canonical_baseline.sql").read_text(encoding="utf-8")
            semantic = (sql_dir / "20261127_places_semantic_search_columns.sql").read_text(encoding="utf-8")
            # Use the canonical places DDL and scalar metadata on PostgreSQL without pgvector.
            ddl = (
                next(line for line in baseline.splitlines() if line.startswith("CREATE TYPE public.price_status")),
                "CREATE FUNCTION public.touch_updated_at" + baseline.split("CREATE FUNCTION public.touch_updated_at", 1)[1]
                .split("-- User preferences", 1)[0],
                "CREATE TABLE public.places" + baseline.split("CREATE TABLE public.places", 1)[1]
                .split("-- Shared directed travel cache", 1)[0],
                "ALTER TABLE public.places\n" + "\n".join(
                    line for line in semantic.splitlines()
                    if line.lstrip().startswith("ADD COLUMN") and "embedding vector" not in line
                ),
            )
            with conn.connection.driver_connection.cursor() as cursor:
                cursor.execute("\n".join(ddl))
            scripts = ScriptDirectory.from_config(Config(str(ROOT / 'backend' / 'alembic.ini')))
            with Operations.context(MigrationContext.configure(conn)):
                for revision in ('20261221_meal_services', '20261222_road_access'):
                    scripts.get_revision(revision).module.upgrade()
            conn.execute(text("INSERT INTO public.places(place_id, name) VALUES ('sentinel', 'Existing place')"))
            snapshot = text("SELECT to_jsonb(p) FROM public.places p WHERE place_id = 'sentinel'")
            sentinel = conn.execute(snapshot).scalar_one()
            with conn.begin_nested() as dry_run:
                assert apply_dataset(conn, dataset) == (67, 0)
                dry_run.rollback()
            assert conn.execute(text("SELECT count(*) FROM public.places")).scalar_one() == 1

            bad = deepcopy(dataset)
            first = next(iter(bad.candidates))
            bad.candidates[first].nightly_cost += 1
            with pytest.raises(ValueError, match="readback"), conn.begin_nested():
                apply_dataset(conn, bad)
            assert conn.execute(text("SELECT count(*) FROM public.places")).scalar_one() == 1
            with pytest.raises(ValueError, match="existing row differs"), conn.begin_nested():
                conn.execute(text("INSERT INTO public.places(place_id, name) VALUES (:id, 'Collision')"), {"id": first})
                apply_dataset(conn, dataset)

            assert apply_dataset(conn, dataset) == (67, 0)
            assert apply_dataset(conn, dataset) == (0, 67)
            assert conn.execute(snapshot).scalar_one() == sentinel
            catalog = PlaceCatalog(engine)

            async def read(statement, **params):
                return conn.execute(statement, params).mappings().all()

            monkeypatch.setattr(catalog, "_query", read)

            async def mapped_hotels():
                assert await catalog.list_areas() == []
                assert await catalog.fetch_references("Ha Noi", "Asia/Ho_Chi_Minh", [first]) == []
                results = {}
                for area in {row["area_id"] for row in dataset.places.values()}:
                    hotels = await catalog.fetch_hotel_candidates(area)
                    assert hotels and all(dataset.places[h.place_id]["area_id"] == area for h in hotels)
                    excluded = hotels[0].place_id
                    assert await catalog.fetch_hotel_candidates(area, excluded=[excluded]) == hotels[1:]
                    offers = await catalog.fetch_hotel_offers(area, "Asia/Ho_Chi_Minh", excluded=[excluded])
                    assert [offer.place_id for offer in offers] == [hotel.place_id for hotel in hotels[1:]]
                    assert all(offer.hotel_stay and offer.price_record_present for offer in offers)
                    exact = await catalog.fetch_references(area, "Asia/Ho_Chi_Minh", [excluded], include_hotels=True)
                    assert [offer.place_id for offer in exact] == [excluded]
                    results[area] = hotels
                return results

            hotels_by_area = asyncio.run(mapped_hotels())
            assert {h.place_id: h for hotels in hotels_by_area.values() for h in hotels} == dataset.candidates

            conn.execute(text("ALTER TABLE places ADD COLUMN embedding real[]"))
            conn.execute(text("""INSERT INTO places(place_id, name, category)
                VALUES ('other-hotel', 'Hotel outside the bundle', 'hotel')"""))

            @contextmanager
            def transaction_connection():
                yield conn

            @asynccontextmanager
            async def embedding_client(settings):
                yield None

            requests = []

            async def embed_texts(client, settings, texts):
                requests.extend(texts)
                return [[1.] + [0.] * 1023 for _ in texts]

            monkeypatch.setattr("ai.agents.recommendation.embeddings.embedding_client", embedding_client)
            monkeypatch.setattr("ai.agents.recommendation.embeddings.embed_texts", embed_texts)
            connection_adapter = SimpleNamespace(connect=transaction_connection, begin=transaction_connection)
            settings = SimpleNamespace(place_embedding_model="test-model", place_embedding_dimensions=1024)
            ids = sorted(dataset.places)
            before = hotel_embedding_snapshot(connection_adapter, settings, ids)
            assert before[0] == 0
            assert asyncio.run(backfill(connection_adapter, settings, 15, hotel_ids=ids)) == 67
            assert asyncio.run(backfill(connection_adapter, settings, 15, hotel_ids=ids)) == 0
            assert len(requests) == 67
            assert hotel_embedding_snapshot(connection_adapter, settings, ids) == (67, before[1])

            travel = load_mock().travel
            for hotels in hotels_by_area.values():
                problem = build_input(hotels, RunOptions(days=3, nights=2), travel, with_hotels=True)
                assert problem.hotel_candidates == hotels
                result = CPSATPlanningEngine().solve(problem)
                assert result.metrics
                assert ItineraryValidator().check(result.itinerary, problem, metrics=result.metrics).validation.is_valid
                selected = dataset.candidates[result.itinerary.selected_hotel_id]
                assert result.itinerary.hotel_nights == 2
                assert result.metrics["total_cost"]["min"] == 2 * selected.nightly_cost
                assert [a.kind for day in result.itinerary.days for a in day.activities] == ["check_in", "check_out"]
            txn.rollback()
    finally:
        engine.dispose()
