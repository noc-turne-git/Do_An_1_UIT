"""Add durable conversation memory with an ordered cursor over original messages."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = '20261221_chat_memory'
down_revision = '20261219_trip_library'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('conversations', sa.Column('rolling_summary', JSONB(), nullable=True))
    op.add_column('conversations', sa.Column('summary_upto_seq', sa.BigInteger(), nullable=False, server_default='0'))
    op.create_check_constraint(
        'conversations_memory_cursor_check', 'conversations',
        "(summary_upto_seq = 0 AND rolling_summary IS NULL) OR "
        "(summary_upto_seq > 0 AND rolling_summary IS NOT NULL AND jsonb_typeof(rolling_summary) = 'object')")
    op.execute('CREATE SEQUENCE public.chat_memory_seq AS bigint')
    op.add_column('messages', sa.Column('memory_seq', sa.BigInteger(), nullable=True))
    op.execute('''
        WITH ordered AS (
            SELECT message_id, row_number() OVER (ORDER BY created_at, message_id) AS seq
            FROM public.messages
        )
        UPDATE public.messages AS m SET memory_seq = ordered.seq
        FROM ordered WHERE m.message_id = ordered.message_id
    ''')
    op.execute("""
        SELECT setval('public.chat_memory_seq', coalesce(max(memory_seq), 1), max(memory_seq) IS NOT NULL)
        FROM public.messages
    """)
    op.alter_column('messages', 'memory_seq', nullable=False,
                    server_default=sa.text("nextval('public.chat_memory_seq')"))
    op.execute('ALTER SEQUENCE public.chat_memory_seq OWNED BY public.messages.memory_seq')
    op.execute('GRANT USAGE ON SEQUENCE public.chat_memory_seq TO authenticated, service_role')
    op.create_index('messages_conversation_memory_idx', 'messages', ['conversation_id', 'memory_seq'], unique=True)


def downgrade():
    op.drop_index('messages_conversation_memory_idx', table_name='messages')
    op.drop_column('messages', 'memory_seq')
    op.drop_constraint('conversations_memory_cursor_check', 'conversations', type_='check')
    op.drop_column('conversations', 'summary_upto_seq')
    op.drop_column('conversations', 'rolling_summary')
