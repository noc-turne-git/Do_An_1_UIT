"""Trip workspace, multiple chats, saved places and sharing."""
from pathlib import Path

from alembic import op
from alembic.util import CommandError

revision = "20261216_workspace"
down_revision = "20261211_clarification_places"
branch_labels = None
depends_on = None


def upgrade():
    source = Path(__file__).resolve().parents[1] / "sql" / "20261216_workspace.sql"
    with op.get_bind().connection.driver_connection.cursor() as cursor:
        cursor.execute(source.read_text(encoding="utf-8"))


def downgrade():
    raise CommandError("Cannot discard workspace data or merge multiple conversations automatically")
