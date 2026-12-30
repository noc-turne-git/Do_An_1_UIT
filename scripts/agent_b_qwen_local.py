"""Prepare an isolated local catalog and Qwen vectors without writing the source DB.

init: generate local credentials; prepare: migrate + resumable backfill; copies Supabase only into an empty catalog;
verify: validate the local catalog and vectors; configure: promote the local pair and retain remote;
ensure: same as prepare, used by dev:all; serve: launch backend with the selected profile.
"""
import argparse
import asyncio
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


def migrate_empty(engine):
    from alembic import command
    from alembic.config import Config

    with engine.begin() as connection:
        existing = inspect(connection).get_table_names(schema="public")
        if existing:
            if "alembic_version" not in existing or "places" not in existing:
                raise RuntimeError("Refusing a nonempty database that was not created by these migrations")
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


def invalidate_embeddings_needing_regeneration(engine):
    """Clear vectors whose document or metadata no longer matches the Qwen contract."""
    from math import isfinite
    from scripts.sync_catalog import source_timestamps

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
        with engine.begin() as connection, source_timestamps(connection):
            connection.execute(text("""
                UPDATE public.places
                SET embedding=NULL, embedding_model=NULL, embedding_hash=NULL, embedded_at=NULL
                WHERE place_id=:place_id
            """), [{"place_id": place_id} for place_id in stale_ids])
    return len(stale_ids)


async def generate(engine, state, batch_size):
    from scripts.sync_catalog import source_timestamps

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
            with engine.begin() as connection, source_timestamps(connection):
                updated = connection.execute(UPDATE_BATCH, updates).rowcount
                if updated != len(rows):
                    raise RuntimeError("Catalog changed during embedding; batch rolled back")
                completed = connection.execute(text("SELECT count(*) FROM public.places WHERE embedding IS NOT NULL")).scalar_one()
            state.update(completed=completed, last_batch_seconds=perf_counter() - started, updated_at=now())
            save(STATE, state)
            print(f"Qwen embeddings: {completed}/{state['total']}; batch {len(rows)} in {state['last_batch_seconds']:.1f}s", flush=True)


def verify(engine):
    """Validate every local vector against its document. Local catalog edits are expected."""
    from math import isfinite

    with engine.connect() as connection:
        rows = connection.execute(text("""
            SELECT place_id, name, area_id, types, primary_taxonomy, taxonomy_tags, address, description,
                   embedding::text AS embedding, embedding_model, embedding_hash, embedded_at
            FROM public.places ORDER BY place_id
        """)).mappings().all()
    if not rows:
        raise RuntimeError("The local catalog is empty; run prepare first")
    areas = {}
    for row in rows:
        areas[row["area_id"] or "unassigned"] = areas.get(row["area_id"] or "unassigned", 0) + 1
        vector = json.loads(row["embedding"]) if row["embedding"] else None
        if (row["embedding_model"] != MODEL or not vector or len(vector) != 1024
                or not all(isfinite(value) for value in vector) or not any(vector)
                or row["embedding_hash"] != sha256(place_text(row).encode()).hexdigest() or not row["embedded_at"]):
            raise RuntimeError(f"Invalid Qwen vector metadata: {row['place_id']}")
    return {"verified": len(rows), "areas": areas, "model": MODEL, "dimensions": 1024, "verified_at": now()}


async def prepare(batch_size):
    """Migrate, then embed new or edited places. Only an empty catalog is copied from Supabase."""
    from scripts.sync_catalog import copy_rows, read_source, summary

    engine = target_engine()
    state = {"status": "preparing", "started_at": now()}
    save(STATE, state)
    try:
        migrate_empty(engine)
        with engine.connect() as connection:
            total = connection.execute(text("SELECT count(*) FROM public.places")).scalar_one()
        if not total:
            print("Local catalog is empty; copying it once from Supabase (read-only).", flush=True)
            state["initial_copy"] = summary(copy_rows(engine, read_source()))
            total = state["initial_copy"]["source_rows"]
        state["invalidated_embeddings"] = invalidate_embeddings_needing_regeneration(engine)
        state.update(status="embedding", total=total)
        save(STATE, state)
        await generate(engine, state, batch_size)
        state.update(verification=verify(engine), status="ready", finished_at=now())
        save(STATE, state)
        print(f"Local catalog ready: {total} places with valid Qwen vectors.", flush=True)
    except Exception as exc:
        state.update(status="failed", error={"type": type(exc).__name__, "message": str(exc)}, updated_at=now())
        save(STATE, state)
        raise
    finally:
        engine.dispose()


def require_compatible(settings, probe=None):
    """Refuse to serve a database that this code or this encoder cannot read."""
    from app.db.compatibility import check_database

    report = check_database(settings)
    if not report["schema"]["ok"]:
        raise RuntimeError(f"Database schema does not match the code: {report['schema']}")
    if not report["embedding"]["ok"]:
        raise RuntimeError(f"Stored vectors do not match the query model: {report['embedding']}")
    if probe is not None and not probe["ok"]:
        raise RuntimeError(f"The query encoder does not reproduce the stored vectors: {probe}")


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
            from scripts.sync_catalog import probe_encoder

            settings = trial_settings()
            engine = target_engine()
            try:
                verify(engine)
                # Also loads the model before the first request.
                probe = asyncio.run(probe_encoder(engine, settings))
            finally:
                engine.dispose()
            require_compatible(settings, probe)
        else:
            try:
                settings = remote_settings()
                require_compatible(settings)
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
