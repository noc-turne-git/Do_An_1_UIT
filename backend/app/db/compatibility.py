"""Check that the connected database matches this code and the configured encoder."""
import logging
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import NullPool

from app.db import models  # noqa: F401  (registers the tables)
from app.db.base import Base
from app.db.session import postgres_url

logger = logging.getLogger(__name__)
BACKEND_ROOT = Path(__file__).resolve().parents[2]
# These columns are queried with SQL and are not declared on PlaceRecord.
EMBEDDING_COLUMNS = {"embedding", "embedding_model", "embedding_hash", "embedded_at"}


def expected_revision():
    return ScriptDirectory.from_config(Config(str(BACKEND_ROOT / "alembic.ini"))).get_revision("canonical@head").revision


def expected_columns():
    columns = {table.name: {column.name for column in table.columns} for table in Base.metadata.tables.values()
               if table.schema in (None, "public")}
    columns["places"] = columns["places"] | EMBEDDING_COLUMNS
    return columns


def compatibility_report(connection, embedding_model):
    from app.repositories.place_catalog import _compatible_models

    actual = {}
    for table, column in connection.execute(text("""SELECT table_name, column_name
            FROM information_schema.columns WHERE table_schema = 'public'""")):
        actual.setdefault(table, set()).add(column)
    missing = {table: sorted(columns - actual.get(table, set()))
               for table, columns in sorted(expected_columns().items()) if columns - actual.get(table, set())}
    revisions = sorted(connection.execute(text("SELECT version_num FROM public.alembic_version")).scalars()) \
        if "alembic_version" in actual else []
    schema = {"ok": not missing, "missing_columns": missing, "revisions": revisions,
              "expected_revision": expected_revision()}
    schema["current"] = schema["expected_revision"] in revisions

    models, missing_vectors = {}, 0
    if "places" in actual and not EMBEDDING_COLUMNS - actual["places"]:
        for model, vectors, total in connection.execute(text("""SELECT embedding_model, count(embedding), count(*)
                FROM public.places WHERE source IS DISTINCT FROM 'mock' GROUP BY embedding_model""")):
            missing_vectors += total - vectors
            if vectors:
                models[model or "unknown"] = vectors
    embedding = {"ok": bool(models) and set(models) <= set(_compatible_models(embedding_model)),
                 "query_model": embedding_model, "stored_models": models, "places_without_vector": missing_vectors}
    return {"ok": schema["ok"] and embedding["ok"], "schema": schema, "embedding": embedding}


def check_database(settings):
    """Read with a short-lived connection, so the check never holds one from the API pool."""
    engine = create_engine(postgres_url(settings.database_url.get_secret_value()), poolclass=NullPool,
                           connect_args={"connect_timeout": 5})
    with engine.connect() as connection:
        connection.execute(text("SET TRANSACTION READ ONLY"))
        return compatibility_report(connection, settings.place_embedding_model)


def log_compatibility(settings):
    try:
        report = check_database(settings)
    except SQLAlchemyError as exc:
        logger.warning("Database compatibility could not be checked: %s", type(exc).__name__)
        return
    schema, embedding = report["schema"], report["embedding"]
    if not schema["ok"]:
        logger.error("Database schema does not match the code. Missing columns: %s. Database revision: %s; "
                     "expected: %s. Catalog queries will fail until migrations run.",
                     schema["missing_columns"], schema["revisions"], schema["expected_revision"])
    if not embedding["ok"]:
        logger.error("Stored place vectors do not match the query model %s: %s. Semantic search is disabled.",
                     embedding["query_model"], embedding["stored_models"] or "no vectors")
    if report["ok"]:
        logger.info("Database compatibility verified: revision=%s model=%s places_without_vector=%s",
                    ",".join(schema["revisions"]), embedding["query_model"], embedding["places_without_vector"])
