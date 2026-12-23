"""Store the decision ledger with the trip, independent of chat deletion."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = '20261222_trip_pref_ledger'
down_revision = '20261222_profile_preferences'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('trips', sa.Column('preference_ledger', JSONB(), nullable=True))
    op.execute('REVOKE INSERT, UPDATE ON public.trips FROM authenticated')
    op.execute('''DO $$ DECLARE columns text; BEGIN
        SELECT string_agg(quote_ident(column_name), ', ') INTO columns
        FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'trips'
          AND column_name <> 'preference_ledger';
        EXECUTE 'GRANT INSERT (' || columns || '), UPDATE (' || columns || ') ON public.trips TO authenticated';
    END $$''')


def downgrade():
    op.drop_column('trips', 'preference_ledger')
    op.execute('GRANT INSERT, UPDATE ON public.trips TO authenticated')
