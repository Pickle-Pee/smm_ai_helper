"""Prepare empty, opt-in native replay fences. No secrets or backfill in DDL."""

import sqlalchemy as sa
from alembic import op

revision = "20261221_0042"
down_revision = "20261210_0041"
branch_labels = None
depends_on = None


def upgrade():
    op.create_index("ix_marketing_runs_type_created", "marketing_runs", ["workflow_type", "created_at"])
    op.create_table(
        "native_marker_key",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("verifier", sa.LargeBinary(), nullable=False),
        sa.CheckConstraint("id = 1", name="ck_native_marker_key_singleton"),
    )
    op.create_table(
        "native_operation_markers",
        sa.Column("owner_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("tag", sa.LargeBinary(), primary_key=True),
        sa.Column("key_id", sa.Integer(), sa.ForeignKey("native_marker_key.id"), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_native_operation_markers_expiry", "native_operation_markers", ["expires_at"])


def downgrade():
    op.execute("LOCK TABLE native_operation_markers IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM native_operation_markers)")):
        raise RuntimeError("native replay markers cannot be discarded")
    op.drop_table("native_operation_markers")
    op.drop_table("native_marker_key")
    op.drop_index("ix_marketing_runs_type_created", table_name="marketing_runs")
