"""Store meal service, dishes, and their evidence separately from opening hours."""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from alembic import op

revision = '20261221_meal_services'
down_revision = '20261219_trip_library'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('places', sa.Column('supported_meals', ARRAY(sa.Text()), nullable=True))
    op.add_column('places', sa.Column('dish_types', ARRAY(sa.Text()), nullable=True))
    op.add_column('places', sa.Column('meal_service_evidence', JSONB(), nullable=True))
    op.create_check_constraint('places_supported_meals', 'places',
        "supported_meals IS NULL OR (supported_meals <@ ARRAY['breakfast','lunch','dinner']::text[] AND array_position(supported_meals,NULL) IS NULL)")


def downgrade():
    op.drop_constraint('places_supported_meals', 'places', type_='check')
    for column in ('meal_service_evidence', 'dish_types', 'supported_meals'):
        op.drop_column('places', column)
