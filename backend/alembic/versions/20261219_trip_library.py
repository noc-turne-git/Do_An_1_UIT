"""Distinguish automatic chat drafts from explicitly created trips."""
import sqlalchemy as sa
from alembic import op

revision = '20261219_trip_library'
down_revision = '20261219_conversation_title'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('trips', sa.Column('is_chat_draft', sa.Boolean(), nullable=False, server_default=sa.false()))
    # The automatic trip and its first workflow were inserted in one transaction
    # (now() is transaction-stable). Keep edited workspaces and saved trips visible.
    op.execute("""
        UPDATE trips AS t SET is_chat_draft = true
        WHERE t.saved_itinerary_id IS NULL AND t.workspace_revision = 0
          AND EXISTS (
            SELECT 1 FROM workflow_requests r
            JOIN conversations c ON c.trip_id = r.trip_id AND c.user_id = t.user_id
            WHERE r.trip_id = t.trip_id AND r.created_at = t.created_at
              AND r.graph_snapshot IS NOT NULL
          )
    """)


def downgrade():
    op.drop_column('trips', 'is_chat_draft')
