"""Make managed preferences writable only through the backend profile service."""
from alembic import op

revision = '20261222_profile_preferences'
down_revision = '20261221_saved_place_notes'
branch_labels = None
depends_on = None


def upgrade():
    op.execute('REVOKE UPDATE ON public.profiles FROM authenticated')
    op.execute('GRANT UPDATE (first_name, last_name, full_name, avatar_url) ON public.profiles TO authenticated')


def downgrade():
    op.execute('GRANT UPDATE ON public.profiles TO authenticated')
