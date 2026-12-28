"""Store a closed experience type and its evidence for variety in visits."""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from alembic import op

revision = '20261228_experience_type'
down_revision = '20261224_merge_tool_memory'
branch_labels = None
depends_on = None

TYPES = (
    'beach', 'bay_lagoon', 'island', 'boat_tour', 'waterfall', 'stream', 'lake', 'cave', 'mountain', 'viewpoint',
    'sand_dune', 'nature_reserve', 'farm_garden', 'urban_park', 'bridge', 'square_landmark', 'walking_street',
    'village', 'craft_village', 'pagoda_temple', 'church', 'assembly_hall', 'palace_tomb', 'old_house',
    'historic_site', 'museum', 'market', 'shopping_center', 'specialty_shop', 'theme_park', 'water_park',
    'hot_spring', 'wildlife', 'cable_car', 'theatre_show', 'sport_play',
)


def upgrade():
    op.add_column('places', sa.Column('experience_type', sa.Text(), nullable=True))
    op.add_column('places', sa.Column('experience_evidence', JSONB(), nullable=True))
    values = ','.join(f"'{value}'" for value in TYPES)
    op.create_check_constraint('places_experience_type', 'places',
                               f'experience_type IS NULL OR experience_type IN ({values})')


def downgrade():
    op.drop_constraint('places_experience_type', 'places', type_='check')
    for column in ('experience_evidence', 'experience_type'):
        op.drop_column('places', column)
