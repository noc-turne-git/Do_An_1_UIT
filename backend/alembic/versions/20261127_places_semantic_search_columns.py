"""Add pgvector and place metadata for semantic search."""

from pathlib import Path

from alembic import op
from alembic.util import CommandError

revision = "20261127_places_semantic_search_columns"
down_revision = "20261125_google_maps_requests"


def upgrade():
    path = (
        Path(__file__).resolve().parents[2]
        / "supabase"
        / "migrations"
        / f"{revision}.sql"
    )
    source = path.read_text(encoding="utf-8")
    if not source.startswith("BEGIN;\n") or not source.endswith("COMMIT;\n"):
        raise CommandError("Unexpected semantic search migration transaction envelope")
    # Alembic owns the transaction, including its revision update.
    op.execute(source.removeprefix("BEGIN;\n").removesuffix("COMMIT;\n"))


def downgrade():
    raise CommandError("Semantic search downgrade would discard stored place metadata")
