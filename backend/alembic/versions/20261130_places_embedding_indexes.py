"""Index place embeddings and taxonomy tags."""

from pathlib import Path

from alembic import op
from alembic.util import CommandError

revision = "20261130_places_embedding_indexes"
down_revision = "20261127_places_semantic_search_columns"


def upgrade():
    path = Path(__file__).resolve().parents[1] / "sql" / f"{revision}.sql"
    source = path.read_text(encoding="utf-8")
    if not source.startswith("BEGIN;\n") or not source.endswith("COMMIT;\n"):
        raise CommandError("Unexpected place indexes migration transaction envelope")
    op.execute(source.removeprefix("BEGIN;\n").removesuffix("COMMIT;\n"))


def downgrade():
    op.execute("DROP INDEX IF EXISTS public.places_embedding_cosine_idx")
