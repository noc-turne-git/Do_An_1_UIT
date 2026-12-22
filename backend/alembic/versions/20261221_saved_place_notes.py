"""Keep user-owned notes and mutation revisions on saved places."""
import sqlalchemy as sa
from alembic import op

revision = '20261221_saved_place_notes'
down_revision = '20261221_chat_memory'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('saved_places', sa.Column('note', sa.Text()))
    op.add_column('saved_places', sa.Column('updated_at', sa.DateTime(timezone=True)))
    op.execute('UPDATE saved_places SET updated_at = saved_at')
    op.alter_column('saved_places', 'updated_at', nullable=False, server_default=sa.func.now())
    op.add_column('saved_places', sa.Column('revision', sa.Uuid(), nullable=False,
                                           server_default=sa.text('gen_random_uuid()')))
    op.create_check_constraint('saved_places_note_length', 'saved_places',
                               'char_length(note) <= 500 AND octet_length(note) <= 2000')


def downgrade():
    op.drop_constraint('saved_places_note_length', 'saved_places', type_='check')
    op.drop_column('saved_places', 'revision')
    op.drop_column('saved_places', 'updated_at')
    op.drop_column('saved_places', 'note')
