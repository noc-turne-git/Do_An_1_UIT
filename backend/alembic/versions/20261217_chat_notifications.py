"""Conversation form fields and per-account trip notifications."""
from alembic import op

revision = '20261217_chat_notifications'
down_revision = '20261216_workspace'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        ALTER TABLE public.conversations ADD COLUMN trip_details jsonb NOT NULL DEFAULT '{}'
            CHECK (jsonb_typeof(trip_details) = 'object');
        CREATE TABLE public.notifications (
            notification_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id uuid NOT NULL REFERENCES public.profiles(id) ON DELETE CASCADE,
            trip_id uuid NOT NULL REFERENCES public.trips(trip_id) ON DELETE CASCADE,
            message text NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            read_at timestamptz
        );
        CREATE INDEX notifications_recent_idx ON public.notifications(user_id, created_at);
        ALTER TABLE public.notifications ENABLE ROW LEVEL SECURITY;
        REVOKE ALL ON public.notifications FROM PUBLIC, anon, authenticated;
        GRANT SELECT, INSERT, UPDATE, DELETE ON public.notifications TO service_role;
        NOTIFY pgrst, 'reload schema';
    """)


def downgrade():
    op.drop_table('notifications', schema='public')
    op.drop_column('conversations', 'trip_details', schema='public')
