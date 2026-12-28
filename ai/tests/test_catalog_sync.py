"""Local edits survive: Supabase rows fill gaps, and replace local rows only on explicit request."""
import asyncio
import json
from hashlib import sha256
from types import SimpleNamespace

import pytest

from scripts.agent_b_qwen_local import guard_target
from scripts.sync_catalog import compare, copy_rows, fingerprint, in_sync, probe_encoder, read_catalog, summary


def row(key, **fields):
    return {"place_id": key, "name": key, "updated_at": "2026-12-28T00:00:00+00:00", **fields}


def catalog(*rows):
    return {item["place_id"]: item for item in rows}


def test_identical_catalogs_ignore_vectors_owned_by_each_database():
    source = catalog(row("a", rating=4.5))
    target = catalog(row("a", rating=4.5, embedding_model="qwen3-embedding:0.6b"))
    difference = compare(source, target)
    assert in_sync(difference) and summary(difference)["identical_fingerprint"]
    assert fingerprint(source) == fingerprint(target)
    # Agent C cites updated_at as price evidence, so a local timestamp is a real difference.
    assert compare(source, catalog(row("a", rating=4.5) | {"updated_at": "2027-01-01T00:00:00+00:00"}))["changed"]


def test_missing_extra_and_changed_rows_are_all_reported():
    difference = compare(catalog(row("a", latitude=1.0), row("b")), catalog(row("a", latitude=2.0), row("local")))
    assert difference["missing"] == ["b"] and difference["extra"] == ["local"]
    assert difference["changed"] == {"a": ["latitude"]}
    assert not in_sync(difference)


def test_a_column_missing_locally_is_a_difference_even_when_the_source_value_is_null():
    difference = compare(catalog(row("a", experience_type=None)), catalog(row("a")))
    assert difference["changed_fields"] == {"experience_type": 1}


def test_sync_refuses_to_write_outside_the_local_database():
    engine = SimpleNamespace(url="postgresql://user:password@remote.example:5432/postgres")
    with pytest.raises(RuntimeError, match="Refusing to write"):
        copy_rows(engine, catalog(row("a")))
    with pytest.raises(RuntimeError):
        guard_target(engine.url)


@pytest.fixture
def stored(monkeypatch):
    """One stored document whose vector points along the first axis."""
    import scripts.sync_catalog as sync
    from scripts.embed_places import place_text

    document = dict(place_id="a", name="Chợ", types=[], primary_taxonomy="market", taxonomy_tags=[], address=None,
                    description=None)
    document.update(vector=json.dumps([1.0, 0.0]), embedding_hash=sha256(place_text(document).encode()).hexdigest())

    class Connection:
        def __enter__(self): return self
        def __exit__(self, *_): return False
        def execute(self, *_): return SimpleNamespace(mappings=lambda: [document])

    monkeypatch.setattr(sync, "read_only", lambda _: None)
    return SimpleNamespace(connect=Connection)


@pytest.mark.parametrize("vector, ok", [([2.0, 0.0], True), ([0.0, 1.0], False)])
def test_probe_rejects_an_encoder_with_another_vector_space(monkeypatch, stored, vector, ok):
    from ai.agents.recommendation import embeddings
    from app.core.config import Settings

    class Client:
        async def __aenter__(self): return self
        async def __aexit__(self, *_): return False

    async def embed(client, settings, texts):
        return [vector for _ in texts]

    monkeypatch.setattr(embeddings, "embedding_client", lambda _: Client())
    monkeypatch.setattr(embeddings, "embed_texts", embed)
    settings = Settings(_env_file=None, database_url=None, place_recommendation_enabled=False,
                        place_embedding_model="qwen3-embedding:0.6b")
    result = asyncio.run(probe_encoder(stored, settings))
    assert result["ok"] is ok and result["samples"] == 1


@pytest.mark.postgres
def test_sync_updates_the_catalog_and_preserves_business_rows(monkeypatch, tmp_path):
    import os
    import scripts.agent_b_qwen_local as local
    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import make_url

    url = os.getenv("SYNC_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set SYNC_TEST_DATABASE_URL to a dedicated empty local PostgreSQL database")
    parsed = make_url(url)
    assert parsed.host == "127.0.0.1" and "test" in parsed.database
    monkeypatch.setattr(local, "guard_target", lambda _: None)
    engine = create_engine(parsed.set(drivername="postgresql+psycopg"))
    user = "00000000-0000-0000-0000-000000000001"
    vector = "[" + ",".join(["1"] + ["0"] * 1023) + "]"
    try:
        local.migrate_empty(engine)
        with engine.begin() as db:
            db.execute(text("INSERT INTO auth.users(id) VALUES (:id)"), {"id": user})
            db.execute(text("""INSERT INTO public.places(place_id, name, latitude, embedding, embedding_model)
                VALUES ('old', 'Old name', 1, CAST(:vector AS vector), 'qwen3-embedding:0.6b'),
                       ('local-only', 'Local only', 2, NULL, NULL)"""), {"vector": vector})
            db.execute(text("INSERT INTO public.saved_places(user_id, place_id, note) VALUES (:id, 'old', 'keep me')"),
                       {"id": user})
        with engine.connect() as db:
            template = read_catalog(db)["local-only"]  # Supabase rows always carry every column
        source = catalog(
            {**template, "place_id": "old", "name": "New name", "latitude": 1.5, "types": ["park"],
             "created_at": "2026-12-01T00:00:00+00:00", "updated_at": "2026-12-03T00:00:00+00:00"},
            {**template, "place_id": "new", "name": "Mới", "latitude": 3.0,
             "created_at": "2026-12-02T00:00:00+00:00", "updated_at": "2026-12-04T00:00:00+00:00"})
        copy_rows(engine, source, output=tmp_path)
        with engine.connect() as db:
            assert dict(db.execute(text("SELECT place_id, name FROM public.places")).all()) == {
                "old": "Old name", "local-only": "Local only", "new": "Mới"}
        with engine.begin() as db:
            db.execute(text("DELETE FROM public.places WHERE place_id = 'new'"))
        for path in tmp_path.glob("*-before.json"):
            path.unlink()
        first = copy_rows(engine, source, overwrite_local=True, output=tmp_path)
        assert first["missing"] == ["new"] and set(first["changed"]) == {"old"} and first["extra"] == ["local-only"]
        with engine.connect() as db:
            places = {r.place_id: r for r in db.execute(text("SELECT * FROM public.places"))}
            assert places["old"].name == "New name" and places["old"].types == ["park"]
            assert places["old"].embedding_model == "qwen3-embedding:0.6b"  # stale vectors are cleared separately
            assert places["new"].name == "Mới" and places["local-only"].name == "Local only"
            assert db.execute(text("SELECT note FROM public.saved_places")).scalar_one() == "keep me"
            assert db.execute(text("SELECT count(*) FROM public.profiles")).scalar_one() == 1
        backup = json.loads(next(tmp_path.glob("*-before.json")).read_text(encoding="utf-8"))
        assert [r["name"] for r in backup["previous_rows"]] == ["Old name"] and backup["inserted"] == ["new"]
        assert local.invalidate_embeddings_needing_regeneration(engine) == 3
        repeated = copy_rows(engine, source, output=tmp_path)
        assert not repeated["missing"] and not repeated["changed"]  # clearing vectors kept the source timestamps
        with engine.begin() as db:  # the trigger still stamps ordinary edits
            db.execute(text("UPDATE public.places SET rating = 4 WHERE place_id = 'local-only'"))
            assert db.execute(text("SELECT updated_at = now() FROM public.places WHERE place_id='local-only'")).scalar_one()
        # A newer source column stops the sync before any write.
        with pytest.raises(RuntimeError, match="lacks source columns"):
            copy_rows(engine, catalog({**source["old"], "name": "Never", "future_column": 1}), overwrite_local=True, output=tmp_path)
        with engine.connect() as db:
            assert db.execute(text("SELECT name FROM public.places WHERE place_id='old'")).scalar_one() == "New name"
    finally:
        engine.dispose()
