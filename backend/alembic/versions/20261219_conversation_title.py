"""Use the workspace title type on both sides of the planning merge."""
import sqlalchemy as sa
from alembic import op
from alembic.util import CommandError

revision = '20261219_conversation_title'
down_revision = '20261219_merge_workspace_planner'
branch_labels = None
depends_on = None


def upgrade():
    op.alter_column('conversations', 'title', type_=sa.Text())


def downgrade():
    raise CommandError('The parent revisions used different title types. Narrowing could lose saved titles.')
