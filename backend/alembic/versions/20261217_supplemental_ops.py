"""Persist reservations and receipts for supplemental searches."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20261217_supplemental_ops"
down_revision = "20261130_profile_names_backfill"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "supplemental_operations",
        sa.Column("operation_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("request_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("workflow_requests.request_id", ondelete="CASCADE"), nullable=False),
        sa.Column("input_revision", sa.Integer(), nullable=False),
        sa.Column("pool_artifact_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("signature", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("charge", postgresql.JSONB(), nullable=False),
        sa.Column("result", postgresql.JSONB(), nullable=True),
        sa.UniqueConstraint("request_id", "input_revision", "pool_artifact_id", "signature",
                            name="supplemental_operation_key"),
        sa.CheckConstraint("input_revision >= 0", name="supplemental_operation_revision"),
        sa.CheckConstraint("status IN ('reserved','sending','reconciling','committed','stale')",
                           name="supplemental_operation_status"),
    )
    op.execute("ALTER TABLE public.supplemental_operations ENABLE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON public.supplemental_operations FROM anon, authenticated")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON public.supplemental_operations TO service_role")


def downgrade():
    op.drop_table("supplemental_operations")
