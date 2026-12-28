"""Prepare an isolated local catalog and Qwen vectors without writing the source DB.

init: generate local credentials; prepare: migrate + snapshot/clone + resumable backfill;
verify: validate the entire clone; configure: promote the local pair and retain remote;
ensure: reuse or prepare the catalog; serve: launch backend with the selected profile.
"""
import argparse
import asyncio
import csv
from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT)]

from dotenv import dotenv_values, set_key
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url

from app.core.config import Settings
from ai.agents.recommendation.embeddings import embed_texts, embedding_client
from scripts.embed_places import READ_BATCH, UPDATE_BATCH, place_text

MODEL = "qwen3-embedding:0.6b"
DB_NAME = "travel_agent_b_qwen_test"
DB_USER = "travel_qwen"
DB_PORT = int(os.environ.get("QWEN_CATALOG_PORT", "55437"))
if DB_PORT not in (55437, 15437):
    raise RuntimeError("Unexpected local Qwen catalog port")
TRIAL_ENV = ROOT / "backend/.env.agent-b-qwen.local"
DOCKER_ENV = ROOT / "docker/agent-b-qwen/.env.local"
PRIMARY_ENV = ROOT / "backend/.env"
REMOTE_ENV = ROOT / "backend/.env.embedding-remote.local"
PROFILE_KEYS = ("DATABASE_URL", "PLACE_EMBEDDING_MODEL", "PLACE_EMBEDDING_BASE_URL",
                "PLACE_EMBEDDING_API_KEY", "PLACE_EMBEDDING_DIMENSIONS")
OUTPUT = ROOT / "logs/agent-b-qwen"
STATE = OUTPUT / "state.json"
MERGED_APPLY = ROOT / "logs/catalog-merge-apply.json"
MERGED_SNAPSHOT = OUTPUT / "catalog-merged.json"
VECTOR_FIELDS = {"embedding", "embedding_model", "embedding_hash", "embedded_at"}
LOCAL_UPDATED_FIELDS = VECTOR_FIELDS | {"updated_at"}


def save(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def now():
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def preparation_lock():
    """Only one worker may own the clone checkpoint and append-only HTTP trace."""
    OUTPUT.mkdir(parents=True, exist_ok=True)
    with (OUTPUT / "prepare.lock").open("a+b") as lock:
        lock.seek(0, 2)
        if lock.tell() == 0:
            lock.write(b"0")
            lock.flush()
        lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise RuntimeError("Another Qwen preparation worker is already running") from None
        try:
            yield
        finally:
            lock.seek(0)
            if os.name == "nt":
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def init_config():
    if TRIAL_ENV.exists() or DOCKER_ENV.exists():
        if not (TRIAL_ENV.exists() and DOCKER_ENV.exists()):
            raise RuntimeError("Incomplete local configuration; refusing to replace credentials")
        trial_settings()
        return
    password = secrets.token_urlsafe(32)
    url = f"postgresql+psycopg://{DB_USER}:{password}@127.0.0.1:55437/{DB_NAME}"
    DOCKER_ENV.parent.mkdir(parents=True, exist_ok=True)
    DOCKER_ENV.write_text(f"POSTGRES_USER={DB_USER}\nPOSTGRES_PASSWORD={password}\nPOSTGRES_DB={DB_NAME}\n",
                          encoding="utf-8")
    TRIAL_ENV.write_text(
        "# Local Qwen profile. The configure command promotes these five settings.\n"
        f"DATABASE_URL={url}\nPLACE_EMBEDDING_MODEL={MODEL}\n"
        "PLACE_EMBEDDING_BASE_URL=http://127.0.0.1:11434/v1\n"
        "PLACE_EMBEDDING_API_KEY=ollama\nPLACE_EMBEDDING_DIMENSIONS=1024\n",
        encoding="utf-8")


def trial_settings():
    if not TRIAL_ENV.exists():
        raise RuntimeError("Run init first")
    values = dotenv_values(TRIAL_ENV)
    # Keep the saved profile canonical. Override only the published Docker port.
    saved_url = make_url(values["DATABASE_URL"])
    guard_target(saved_url, port=55437)
    runtime_url = saved_url.set(port=DB_PORT).render_as_string(hide_password=False)
    settings = Settings(_env_file=PRIMARY_ENV, database_url=runtime_url, place_embedding_model=values["PLACE_EMBEDDING_MODEL"],
                        place_embedding_base_url=values["PLACE_EMBEDDING_BASE_URL"],
                        place_embedding_api_key=values["PLACE_EMBEDDING_API_KEY"],
                        place_embedding_dimensions=values["PLACE_EMBEDDING_DIMENSIONS"])
    guard_target(settings.database_url.get_secret_value())
    if settings.place_embedding_model != MODEL or settings.place_embedding_base_url != "http://127.0.0.1:11434/v1":
        raise RuntimeError("The trial must use local Qwen")
    return settings


def write_env_values(path, values):
    """Replace a whole dotenv file atomically; preserve unrelated settings."""
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(path.read_text(encoding="utf-8") if path.exists() else "", encoding="utf-8")
    try:
        for key, value in values.items():
            set_key(temporary, key, value, quote_mode="always")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def configure_primary():
    init_config()
    current = dotenv_values(PRIMARY_ENV)
    local = dotenv_values(TRIAL_ENV)
    if not REMOTE_ENV.exists():
        database = current.get("DATABASE_URL")
        if database and database != local["DATABASE_URL"]:
            write_env_values(REMOTE_ENV, {key: current.get(key) or "" for key in PROFILE_KEYS})
    if any(current.get(key) != local[key] for key in PROFILE_KEYS):
        write_env_values(PRIMARY_ENV, {key: local[key] for key in PROFILE_KEYS})
    print("Primary: Qwen + local PostgreSQL.")
    if REMOTE_ENV.exists():
        print("Remote settings retained in backend/.env.embedding-remote.local.")
    else:
        print("Remote profile not configured; see backend/.env.embedding-remote.example.")


def remote_settings():
    path = REMOTE_ENV if REMOTE_ENV.exists() else PRIMARY_ENV
    values = dotenv_values(path)
    missing = [key for key in PROFILE_KEYS if not values.get(key)]
    if missing:
        raise RuntimeError(f"Incomplete remote profile in {path.name}: missing {', '.join(missing)}. "
                           "See backend/.env.embedding-remote.example.")
    database = make_url(values["DATABASE_URL"])
    if (database.host in {"127.0.0.1", "localhost", "::1"}
            and database.port in (55437, 15437) and database.database == DB_NAME):
        raise RuntimeError(f"Remote profile in {path.name} points to the local Docker catalog. "
                           "Configure its Supabase DATABASE_URL or use npm run dev:all.")
    # Database location selects this profile. Its real encoder can also be Qwen;
    # keep the configured model/endpoint paired with that database's vectors.
    return Settings(_env_file=PRIMARY_ENV, database_url=values["DATABASE_URL"],
        place_embedding_model=values["PLACE_EMBEDDING_MODEL"], place_embedding_base_url=values["PLACE_EMBEDDING_BASE_URL"],
        place_embedding_api_key=values["PLACE_EMBEDDING_API_KEY"], place_embedding_dimensions=values["PLACE_EMBEDDING_DIMENSIONS"])


def guard_target(url, *, port=None):
    parsed = make_url(url)
    expected = DB_PORT if port is None else port
    if not (expected in (55437, 15437) and parsed.get_backend_name() == "postgresql" and parsed.host == "127.0.0.1"
            and parsed.port == expected and parsed.database == DB_NAME and parsed.username == DB_USER):
        raise RuntimeError("Refusing to write outside the dedicated local Qwen test database")


def target_engine():
    settings = trial_settings()
    return create_engine(settings.database_url.get_secret_value(), connect_args={"connect_timeout": 10})


def source_snapshot():
    source = remote_settings()
    url = make_url(source.database_url.get_secret_value()).set(drivername="postgresql+psycopg")
    if url.host == "127.0.0.1" and url.port in (55437, 15437):
        raise RuntimeError("Source and target must be different")
    engine = create_engine(url, isolation_level="REPEATABLE READ", connect_args={
        "connect_timeout": 10, "options": "-c default_transaction_read_only=on -c statement_timeout=30000"})
    try:
        with engine.connect() as connection:
            connection.execute(text("SET TRANSACTION READ ONLY"))
            if connection.execute(text("SHOW transaction_read_only")).scalar_one() != "on":
                raise RuntimeError("Source connection must be read-only")
            rows = connection.execute(text("SELECT to_jsonb(p) FROM public.places p ORDER BY place_id")).scalars().all()
        digest = sha256(json.dumps(rows, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
        return {"captured_at": now(), "source_transaction_read_only": True, "sha256": digest, "rows": rows}
    finally:
        engine.dispose()


def migrate_empty(engine):
    from alembic import command
    from alembic.config import Config

    with engine.begin() as connection:
        existing = inspect(connection).get_table_names(schema="public")
        if existing:
            if not (OUTPUT / "source-catalog.json").exists() or "alembic_version" not in existing:
                raise RuntimeError("Refusing a nonempty database without the matching local snapshot")
        else:
            connection.execute(text("""DO $$ BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='anon') THEN CREATE ROLE anon NOLOGIN; END IF;
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='authenticated') THEN CREATE ROLE authenticated NOLOGIN; END IF;
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='service_role') THEN CREATE ROLE service_role NOLOGIN BYPASSRLS; END IF;
            END $$"""))
            connection.execute(text("CREATE SCHEMA auth"))
            connection.execute(text("CREATE TABLE auth.users(id uuid PRIMARY KEY, raw_user_meta_data jsonb NOT NULL DEFAULT '{}')"))
            connection.execute(text("""CREATE FUNCTION auth.uid() RETURNS uuid LANGUAGE sql STABLE AS $$
                SELECT nullif(current_setting('request.jwt.claim.sub', true), '')::uuid $$"""))
            connection.execute(text("GRANT USAGE ON SCHEMA auth, public TO anon, authenticated, service_role"))
    config = Config(str(ROOT / "backend/alembic.ini"))
    config.attributes["database_url"] = engine.url.render_as_string(hide_password=False)
    command.upgrade(config, "canonical@head")


# Local additions stay separate from the immutable remote snapshot.
def local_places():
    return [{
        "place_id": "local-nha_trang-cafe-culture", "area_id": "nha_trang",
        "name": "Café Culture", "types": ["cafe", "coffee_shop", "food"],
        "primary_taxonomy": "restaurant", "taxonomy_tags": ["restaurant"],
        "description": "Quán cà phê và brunch. https://cafeculturebrunchclub.com/",
        "address": "120/25-26 Nguyễn Thiện Thuật, Nha Trang",
        "latitude": 12.2388, "longitude": 109.1967, "business_status": "OPERATIONAL",
        "opening_hours_verified": True, "last_verified_at": "2026-12-21T00:00:00+07:00",
        "opening_hours": {"timezone": "Asia/Ho_Chi_Minh", "special_hours": [],
                          "weekly_schedule": [{"weekday": i, "open": "09:00", "close": "15:30",
                                               "is_closed": False} for i in range(2, 8)]},
        "visit_duration": {"min_minutes": 30, "typical_minutes": 45, "max_minutes": 60,
                           "source": "estimated", "confidence": 0.5},
        "price": {"currency": "VND", "min": 65000, "max": 90000, "price_status": "ESTIMATED", "scope": "cafe_visit",
                  "unit": "VND_PER_PERSON_VISIT", "source_urls": ["https://cafeculturebrunchclub.com/menu/"],
                  "meal_option": {"currency": "VND", "min": 140000, "max": 330000,
                                  "price_status": "ESTIMATED", "scope": "main_dish_meal",
                                  "unit": "VND_PER_PERSON_MEAL",
                                  "source_urls": ["https://cafeculturebrunchclub.com/menu/"]}},
    }]


def merged_catalog_count():
    """Return the explicitly applied merge size for this local target, if any."""
    if not MERGED_APPLY.exists():
        return None
    try:
        report = json.loads(MERGED_APPLY.read_text(encoding="utf-8"))
        target = report.get("sources", {}).get("docker_qwen", {}).get("target", {})
        if (report.get("mode") != "applied_with_backups"
                or target.get("host") != "127.0.0.1"
                or target.get("port") != 55437
                or target.get("database") != DB_NAME):
            return None
        count = report.get("apply", {}).get("merged_place_ids")
        return count if isinstance(count, int) and count > 0 else None
    except (OSError, json.JSONDecodeError, TypeError):
        return None


def merged_catalog_snapshot(engine):
    """Adopt the intentionally merged catalog as the document baseline once."""
    if MERGED_SNAPSHOT.exists():
        return json.loads(MERGED_SNAPSHOT.read_text(encoding="utf-8"))
    expected_count = merged_catalog_count()
    if expected_count is None:
        return None
    with engine.connect() as connection:
        rows = connection.execute(text("""
            SELECT to_jsonb(p) - ARRAY[
                'embedding', 'embedding_model', 'embedding_hash', 'embedded_at'
            ] AS row
            FROM public.places p ORDER BY place_id
        """)).scalars().all()
    if len(rows) != expected_count:
        return None
    digest = sha256(json.dumps(rows, sort_keys=True, ensure_ascii=False,
                               separators=(",", ":")).encode()).hexdigest()
    snapshot = {"captured_at": now(), "catalog_kind": "merged", "sha256": digest, "rows": rows}
    save(MERGED_SNAPSHOT, snapshot)
    return snapshot


def invalidate_embeddings_needing_regeneration(engine):
    """Clear vectors whose document or metadata no longer matches the Qwen contract."""
    from math import isfinite

    with engine.connect() as connection:
        rows = connection.execute(text("""
            SELECT place_id, name, types, primary_taxonomy, taxonomy_tags, address, description,
                   embedding, embedding_model, embedding_hash, embedded_at
            FROM public.places ORDER BY place_id
        """)).mappings().all()
    stale_ids = []
    for row in rows:
        vector = row["embedding"]
        if isinstance(vector, str):
            try:
                vector = json.loads(vector)
            except json.JSONDecodeError:
                vector = None
        valid = (vector is not None and row["embedding_model"] == MODEL
                 and row["embedded_at"] is not None
                 and row["embedding_hash"] == sha256(place_text(row).encode()).hexdigest()
                 and len(vector) == 1024 and all(isfinite(value) for value in vector)
                 and any(vector))
        if not valid:
            stale_ids.append(row["place_id"])
    if stale_ids:
        with engine.begin() as connection:
            connection.execute(text("""
                UPDATE public.places
                SET embedding=NULL, embedding_model=NULL, embedding_hash=NULL, embedded_at=NULL
                WHERE place_id=:place_id
            """), [{"place_id": place_id} for place_id in stale_ids])
    return len(stale_ids)


def reviewed_locations():
    """Apply only the two reviewed corrections to the old Nha Trang snapshot."""
    original = {
        # Market building, https://www.openstreetmap.org/relation/16755650
        "curated-nha_trang-6849908705c7": (12.276, 109.213, "Đường Vĩnh Hải, Vĩnh Hải, Nha Trang, Khánh Hòa"),
        # Visitor parking, https://www.openstreetmap.org/node/11668326621
        "curated-nha_trang-54ce345e7e5e": (12.4235, 109.08, "Xã Ninh Sim, Ninh Hòa, Khánh Hòa"),
    }
    with (ROOT / "data/places_nha_trang.csv").open(encoding="utf-8-sig", newline="") as source:
        for row in csv.DictReader(source):
            key = row["place_id"]
            if key in original:
                yield key, original[key], dict(latitude=float(row["latitude"]),
                                               longitude=float(row["longitude"]), address=row["address"])


def add_local_places(engine):
    guard_target(engine.url)
    with engine.begin() as connection:
        access = json.loads((ROOT / "data/road_access.json").read_text(encoding="utf-8"))
        for key, point in access.items():
            connection.execute(text("""
                UPDATE public.places SET routing_latitude=:latitude, routing_longitude=:longitude,
                    routing_label=:label
                WHERE place_id=:id AND routing_latitude IS NULL AND routing_longitude IS NULL
                    AND routing_label IS NULL
            """), dict(point, id=key))
        for key, (lat, lon, address), corrected in reviewed_locations():
            # Address is part of place_text. generate() rebuilds these two vectors.
            connection.execute(text("""
                UPDATE public.places SET latitude=:latitude, longitude=:longitude, address=:address,
                    embedding=NULL, embedding_model=NULL, embedding_hash=NULL, embedded_at=NULL
                WHERE place_id=:id AND area_id='nha_trang'
                    AND latitude=:old_lat AND longitude=:old_lon AND address=:old_address
            """), dict(corrected, id=key, old_lat=lat, old_lon=lon, old_address=address))
        for place in local_places():
            columns = ", ".join(place)
            connection.execute(text(f"INSERT INTO public.places ({columns}) SELECT {columns} "
                                    "FROM jsonb_populate_record(NULL::public.places, CAST(:data AS jsonb)) "
                                    "ON CONFLICT (place_id) DO NOTHING"), {"data": json.dumps(place)})
            if "meal_option" in place["price"]:
                # Upgrade only the local seed's original beverage quote.
                old = {k: v for k, v in place["price"].items() if k != "meal_option"}
                connection.execute(text("""UPDATE public.places SET price=CAST(:price AS jsonb)
                    WHERE place_id=:id AND price=CAST(:old AS jsonb)"""),
                    {"price": json.dumps(place["price"]), "old": json.dumps(old), "id": place["place_id"]})


def clone_catalog(engine):
    snapshot_path = OUTPUT / "source-catalog.json"
    if snapshot_path.exists():
        snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
    else:
        snapshot = source_snapshot()
        save(snapshot_path, snapshot)
    with engine.begin() as connection:
        count = connection.execute(text("SELECT count(*) FROM public.places")).scalar_one()
        if count:
            merged_count = merged_catalog_count()
            source_count_ok = len(snapshot["rows"]) <= count <= len(snapshot["rows"]) + len(local_places())
            merged_count_ok = merged_count is not None and count == merged_count
            if not source_count_ok and not merged_count_ok:
                raise RuntimeError("Clone count differs from the saved snapshot; refusing to overwrite")
            return snapshot
        columns = set(connection.execute(text("SELECT column_name FROM information_schema.columns "
                                              "WHERE table_schema='public' AND table_name='places'")).scalars())
        source_columns = set().union(*(row.keys() for row in snapshot["rows"]))
        if source_columns - columns:
            raise RuntimeError(f"Canonical clone schema lacks source fields: {sorted(source_columns - columns)}")
        rows = [{key: value for key, value in row.items() if key not in VECTOR_FIELDS} for row in snapshot["rows"]]
        # PostgreSQL converts the JSON values using the canonical column types.
        statement = text("INSERT INTO public.places SELECT (jsonb_populate_record(NULL::public.places, CAST(:payload AS jsonb))).*")
        connection.execute(statement, [{"payload": json.dumps(row, ensure_ascii=False)} for row in rows])
    return snapshot


async def generate(engine, state, batch_size):
    settings = trial_settings().model_copy(update={"llm_timeout_seconds": 180, "disable_execution_timeouts": False})
    evidence = OUTPUT / "embedding-http"
    evidence.mkdir(parents=True, exist_ok=True)
    response_number = max([int(path.stem.split("-")[-1]) for path in evidence.glob("response-*.json")] or [0])

    async def record(response):
        nonlocal response_number
        raw = await response.aread()
        response_number += 1
        (evidence / f"request-{response_number:05d}.json").write_bytes(response.request.content)
        (evidence / f"response-{response_number:05d}.json").write_bytes(raw)
        state["http_responses"] = response_number
        state["last_http_status"] = response.status_code
        save(STATE, state)

    async with embedding_client(settings) as client:
        client._client.event_hooks["response"].append(record)
        while True:
            with engine.connect() as connection:
                rows = connection.execute(READ_BATCH, {"force": False, "after": None,
                    "batch_size": batch_size, "hotels_only": False, "hotel_ids": []}).mappings().all()
            if not rows:
                return
            contents = [place_text(row) for row in rows]
            started = perf_counter()
            vectors = await embed_texts(client, settings, contents)
            updates = [{"place_id": row["place_id"], "row_version": row["row_version"], "embedding": vector,
                        "model": MODEL, "embedding_hash": sha256(content.encode()).hexdigest(),
                        "force": False, "hotels_only": False, "hotel_ids": []}
                       for row, content, vector in zip(rows, contents, vectors, strict=True)]
            with engine.begin() as connection:
                updated = connection.execute(UPDATE_BATCH, updates).rowcount
                if updated != len(rows):
                    raise RuntimeError("Catalog changed during embedding; batch rolled back")
                completed = connection.execute(text("SELECT count(*) FROM public.places WHERE embedding IS NOT NULL")).scalar_one()
            state.update(completed=completed, last_batch_seconds=perf_counter() - started, updated_at=now())
            save(STATE, state)
            print(f"Qwen embeddings: {completed}/{state['total']}; batch {len(rows)} in {state['last_batch_seconds']:.1f}s", flush=True)


def verify(engine, *, allow_missing=False):
    from math import isfinite

    snapshot = merged_catalog_snapshot(engine)
    merged = snapshot is not None
    if snapshot is None:
        snapshot = json.loads((OUTPUT / "source-catalog.json").read_text(encoding="utf-8"))
    expected = {row["place_id"]: row for row in snapshot["rows"]}
    if not merged:
        for key, original, corrected in reviewed_locations():
            row = expected.get(key)
            if row and (row["latitude"], row["longitude"], row["address"]) == original:
                expected[key] = {**row, **corrected}
        for place in local_places():
            if place["place_id"] in expected:
                raise RuntimeError("Local addition conflicts with source snapshot")
            expected[place["place_id"]] = place
    with engine.connect() as connection:
        rows = connection.execute(text("SELECT to_jsonb(p) FROM public.places p ORDER BY place_id")).scalars().all()
    if {row["place_id"] for row in rows} != expected.keys():
        raise RuntimeError("Clone IDs differ from source snapshot")
    areas = {}
    for row in rows:
        before = expected[row["place_id"]]
        if any(row[key] != value for key, value in before.items() if key not in LOCAL_UPDATED_FIELDS):
            # timestamptz JSON formatting may differ by session timezone; clone
            # and source are compared below via typed UTC values for those fields.
            differing = [key for key, value in before.items() if key not in LOCAL_UPDATED_FIELDS and row[key] != value]
            for key in differing:
                if key not in {"created_at", "updated_at", "last_verified_at"} or not row[key] or not before[key]:
                    raise RuntimeError(f"Clone source field changed: {row['place_id']}.{key}")
                if datetime.fromisoformat(row[key]) != datetime.fromisoformat(before[key]):
                    raise RuntimeError(f"Clone timestamp changed: {row['place_id']}.{key}")
        areas[row["area_id"] or "unassigned"] = areas.get(row["area_id"] or "unassigned", 0) + 1
        if allow_missing and row["embedding"] is None:
            continue
        vector = json.loads(row["embedding"]) if isinstance(row["embedding"], str) else row["embedding"]
        if (row["embedding_model"] != MODEL or not vector or len(vector) != 1024
                or not all(isfinite(value) for value in vector) or not any(vector)
                or row["embedding_hash"] != sha256(place_text(row).encode()).hexdigest() or not row["embedded_at"]):
            raise RuntimeError(f"Invalid Qwen vector metadata: {row['place_id']}")
    return {"verified": len(rows), "areas": areas, "model": MODEL, "dimensions": 1024,
            "catalog_kind": "merged" if merged else "source_clone", "verified_at": now()}


async def prepare(batch_size):
    OUTPUT.mkdir(parents=True, exist_ok=True)
    engine = target_engine()
    state = {"status": "preparing", "started_at": now(), "source_database_writes": 0}
    save(STATE, state)
    try:
        if not (OUTPUT / "source-catalog.json").exists():
            save(OUTPUT / "source-catalog.json", source_snapshot())
        migrate_empty(engine)
        snapshot = clone_catalog(engine)
        add_local_places(engine)
        from scripts.backfill_meal_catalog import backfill
        backfill(engine)
        invalidated = invalidate_embeddings_needing_regeneration(engine)
        count = verify(engine, allow_missing=True)["verified"]
        state.update(status="embedding", total=count, invalidated_embeddings=invalidated,
                     source_sha256=snapshot["sha256"])
        save(STATE, state)
        await generate(engine, state, batch_size)
        state.update(verification=verify(engine), status="verifying_source")
        save(STATE, state)
        after = source_snapshot()
        state["source_fingerprint_unchanged"] = after["sha256"] == snapshot["sha256"]
        state["source_after_sha256"] = after["sha256"]
        if not state["source_fingerprint_unchanged"]:
            raise RuntimeError("Source catalog changed since snapshot; inspect before claiming source parity")
        state.update(status="ready", finished_at=now())
        save(STATE, state)
    except Exception as exc:
        state.update(status="failed", error={"type": type(exc).__name__, "message": str(exc)}, updated_at=now())
        save(STATE, state)
        raise
    finally:
        engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["init", "configure", "prepare", "ensure", "verify", "serve"])
    parser.add_argument("--batch-size", type=int, default=10)
    parser.add_argument("--port", type=int, default=8002)
    parser.add_argument("--profile", choices=["qwen", "remote"], default="qwen")
    parser.add_argument("--reload", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.batch_size <= 10:
        parser.error("batch-size must be 1..10 on the CPU trial")
    if args.action == "init":
        init_config()
        print("Local credentials/configuration ready; backend/.env unchanged.")
    elif args.action == "configure":
        configure_primary()
    elif args.action in {"prepare", "ensure"}:
        with preparation_lock():
            ready = STATE.exists() and json.loads(STATE.read_text(encoding="utf-8")).get("status") == "ready"
            if args.action == "ensure" and ready:
                engine = target_engine()
                try:
                    migrate_empty(engine)
                    add_local_places(engine)
                    from scripts.backfill_meal_catalog import backfill
                    backfill(engine)
                    invalidated = invalidate_embeddings_needing_regeneration(engine)
                    count = verify(engine, allow_missing=True)["verified"]
                    state = json.loads(STATE.read_text(encoding="utf-8"))
                    state["total"] = count
                    state["invalidated_embeddings"] = invalidated
                    save(STATE, state)
                    asyncio.run(generate(engine, state, args.batch_size))
                    verification = verify(engine)
                    state["verification"] = verification
                    save(STATE, state)
                    print(f"Qwen catalog ready: {verification['verified']} valid vectors.")
                finally:
                    engine.dispose()
            else:
                asyncio.run(prepare(args.batch_size))
    elif args.action == "verify":
        engine = target_engine()
        try:
            print(json.dumps(verify(engine), ensure_ascii=False, indent=2))
        finally:
            engine.dispose()
    else:
        if args.profile == "qwen":
            if not STATE.exists() or json.loads(STATE.read_text(encoding="utf-8"))["status"] != "ready":
                parser.error("The complete Qwen catalog must be ready before serving")
            engine = target_engine()
            try:
                verify(engine)
            finally:
                engine.dispose()
            settings = trial_settings()
            async def warmup():
                async with embedding_client(settings) as client:
                    await embed_texts(client, settings, ["Kiểm tra khởi động embedding địa điểm."])
            asyncio.run(warmup())
        else:
            try:
                settings = remote_settings()
            except RuntimeError as exc:
                parser.error(str(exc))
        overrides = {"DATABASE_URL": settings.database_url.get_secret_value(),
            "PLACE_EMBEDDING_MODEL": settings.place_embedding_model,
            "PLACE_EMBEDDING_BASE_URL": settings.place_embedding_base_url,
            "PLACE_EMBEDDING_API_KEY": settings.place_embedding_api_key.get_secret_value(),
            "PLACE_EMBEDDING_DIMENSIONS": str(settings.place_embedding_dimensions)}
        environment = {**os.environ, **overrides}
        command = [sys.executable, "-B", "-m", "uvicorn", "app.main:app", "--app-dir", str(ROOT / "backend"),
                   "--host", "127.0.0.1", "--port", str(args.port)]
        if args.reload:
            command.extend(["--reload", "--reload-dir", str(ROOT / "backend"), "--reload-dir", str(ROOT / "ai"),
                            "--reload-dir", str(ROOT / "shared")])
        print(f"Backend profile={args.profile}; model={settings.place_embedding_model}; port={args.port}", flush=True)
        raise SystemExit(subprocess.call(command, cwd=ROOT, env=environment))


if __name__ == "__main__":
    main()
