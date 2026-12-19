"""Persist user-defined conversation titles."""
import sqlalchemy as sa
from alembic import op
from alembic.util import CommandError

revision = "20261218_chat_title"
down_revision = "20261218_save_trip"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('conversations', sa.Column('title', sa.String(120), nullable=True), if_not_exists=True)


def downgrade():
    raise CommandError("Cannot discard conversation titles shared with the workspace migration")
