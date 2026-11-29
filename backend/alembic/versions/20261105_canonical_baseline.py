"""Canonical Supabase baseline.

This is a separate Alembic branch from legacy revision 0001.  It provisions an
empty Supabase PostgreSQL database from the immutable canonical baseline SQL.
Existing canonical databases must be schema-verified and stamped manually;
this revision must never be run against a populated database.
"""
from hashlib import sha256
from pathlib import Path

from alembic import op
from alembic.util import CommandError
from sqlalchemy import text


revision = "20261105_canonical_baseline"
down_revision = None
branch_labels = ("canonical",)
depends_on = None

# Pin the committed canonical schema from before the semantic-search migration.
BASELINE_SHA256 = "272b65ca87e5771d83b5c5712ea3cb12192150734ad745b3c157ae7544295512"
BASELINE_HEADER = (
    "-- Fresh Supabase database only. Not an upgrade of Alembic revision 0001.\n"
    "-- Execute as database owner in Supabase SQL Editor; never with a client key.\n"
    "BEGIN;\n"
)


def _baseline_sql() -> str:
    path = Path(__file__).resolve().parents[2] / "supabase" / "canonical_baseline.sql"
    source = path.read_text(encoding="utf-8")
    if sha256(source.encode("utf-8")).hexdigest() != BASELINE_SHA256:
        raise CommandError("Canonical baseline SQL changed; create a new migration instead")
    if not source.startswith(BASELINE_HEADER) or not source.endswith("COMMIT;\n"):
        raise CommandError("Unexpected canonical baseline transaction envelope")
    return source.removeprefix(BASELINE_HEADER).removesuffix("COMMIT;\n")


def upgrade():
    bind = op.get_bind()
    if bind.execute(text("SELECT to_regclass('public.trips') IS NOT NULL")).scalar():
        raise CommandError(
            "Existing trips table without a canonical baseline revision. "
            "Verify the database schema before stamping its matching revision."
        )
    with bind.connection.driver_connection.cursor() as cursor:
        cursor.execute(_baseline_sql())


def downgrade():
    raise CommandError("Canonical baseline downgrade is intentionally unsupported; it would destroy data")
