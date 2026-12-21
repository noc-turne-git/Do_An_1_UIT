"""Keep the road access point separate from the geographic marker."""
from alembic import op
import sqlalchemy as sa

revision = '20261222_road_access'
down_revision = '20261221_meal_services'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('places', sa.Column('routing_latitude', sa.Double()))
    op.add_column('places', sa.Column('routing_longitude', sa.Double()))
    op.add_column('places', sa.Column('routing_label', sa.Text()))
    op.create_check_constraint('places_road_access', 'places', """
        (routing_latitude IS NULL AND routing_longitude IS NULL AND routing_label IS NULL)
        OR (routing_latitude IS NOT NULL AND routing_longitude IS NOT NULL
            AND routing_latitude BETWEEN -90 AND 90 AND routing_longitude BETWEEN -180 AND 180
            AND routing_label IS NOT NULL AND btrim(routing_label) <> '')
    """)


def downgrade():
    op.drop_constraint('places_road_access', 'places', type_='check')
    for column in ('routing_label', 'routing_longitude', 'routing_latitude'):
        op.drop_column('places', column)
