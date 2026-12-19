"""Record the itinerary explicitly saved by the traveler."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20261218_save_trip"
down_revision = "20261218_estimated_free_cost"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('trips', sa.Column('saved_itinerary_id', postgresql.UUID(as_uuid=True)))
    op.create_foreign_key('trip_saved_itinerary_fk', 'trips', 'workflow_artifacts',
                          ['saved_itinerary_id'], ['artifact_id'], ondelete='SET NULL')


def downgrade():
    op.drop_constraint('trip_saved_itinerary_fk', 'trips', type_='foreignkey')
    op.drop_column('trips', 'saved_itinerary_id')
