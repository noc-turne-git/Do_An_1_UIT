"""Allow relative-day itineraries when travel dates have not been provided."""
from alembic import op
import sqlalchemy as sa

revision = '20261223_optional_dates'
down_revision = '20261222_road_access'
branch_labels = None
depends_on = None


def upgrade():
    op.alter_column('itinerary_days', 'date', existing_type=sa.Date(), nullable=True)


def downgrade():
    # Refuse to invent dates or delete undated schedules during a downgrade.
    op.alter_column('itinerary_days', 'date', existing_type=sa.Date(), nullable=False)
