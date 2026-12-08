"""Persist Web admission markers and immutable result snapshots."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB


revision = "20261208_0030"
down_revision = "20261208_0029"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("workspace_messages", sa.Column("generation_context", JSONB()))
    op.add_column("workspace_messages", sa.Column("core_claimed", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_unique_constraint("uq_workspace_message_thread", "workspace_messages", ["id", "thread_id"])
    op.create_table(
        "workspace_result_snapshots",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("assistant_id", sa.Uuid(), nullable=False, unique=True),
        sa.Column("request_id", sa.Uuid(), nullable=False, unique=True),
        sa.Column("thread_id", sa.Uuid(), nullable=False),
        sa.Column("seq", sa.BigInteger(), nullable=False),
        sa.Column("state", sa.String(32), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("schema_version", sa.String(64), nullable=False),
        sa.Column("writer_version", sa.String(80), nullable=False),
        sa.Column("payload_hash", sa.String(64), nullable=False),
        sa.Column("payload", JSONB(), nullable=False),
        sa.Column("run_id", sa.String(64)),
        sa.Column("source_completed_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["request_id", "thread_id"], ["workspace_messages.id", "workspace_messages.thread_id"], ondelete="CASCADE"),
        sa.UniqueConstraint("thread_id", "seq"),
        sa.CheckConstraint("seq >= 1", name="ck_workspace_snapshot_sequence"),
    )


def downgrade():
    op.execute("LOCK TABLE workspace_result_snapshots, workspace_messages IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM workspace_messages WHERE generation_context IS NOT NULL OR core_claimed)")):
        raise RuntimeError("cannot discard saved Workspace execution provenance")
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM workspace_result_snapshots)")):
        raise RuntimeError("cannot discard saved Workspace results")
    op.drop_table("workspace_result_snapshots")
    op.drop_constraint("uq_workspace_message_thread", "workspace_messages", type_="unique")
    op.drop_column("workspace_messages", "core_claimed")
    op.drop_column("workspace_messages", "generation_context")
