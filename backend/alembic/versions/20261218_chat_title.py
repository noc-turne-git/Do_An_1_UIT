"""Persist user-defined conversation titles."""
import sqlalchemy as sa
from alembic import op

revision = "20261218_chat_title"
down_revision = "20261218_save_trip"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('conversations', sa.Column('title', sa.String(120), nullable=True))


def downgrade():
    op.drop_column('conversations', 'title')
