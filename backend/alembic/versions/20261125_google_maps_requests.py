"""Store Google Maps request reservations across workers."""
from alembic import op

revision = "20261125_google_maps_requests"
down_revision = "20261117_anonymous_chat_sessions"


def upgrade():
    op.execute("CREATE TABLE IF NOT EXISTS google_maps_requests (reserved_at timestamptz NOT NULL)")
    op.execute("CREATE INDEX IF NOT EXISTS google_maps_requests_reserved_at_idx ON google_maps_requests (reserved_at)")
    op.execute("ALTER TABLE google_maps_requests ENABLE ROW LEVEL SECURITY")
    op.execute("""CREATE TABLE IF NOT EXISTS google_maps_trip_usage (
        trip_id uuid PRIMARY KEY, used integer NOT NULL, request_limit integer NOT NULL
    )""")
    op.execute("ALTER TABLE google_maps_trip_usage ENABLE ROW LEVEL SECURITY")


def downgrade():
    op.execute("DROP TABLE google_maps_trip_usage")
    op.execute("DROP TABLE google_maps_requests")
