"""Add project-scoped Web threads and durable request inputs."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB


revision = "20261208_0029"
down_revision = "20261130_0028"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "workspace_threads",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id", deferrable=True, initially="DEFERRED"), nullable=False),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("title", sa.String(200)),
        sa.Column("request_key", sa.Uuid()),
        sa.Column("request_hash", sa.String(64)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("deleted_at", sa.DateTime(timezone=True)),
        sa.ForeignKeyConstraint(["project_id", "org_id"], ["projects.id", "projects.org_id"], ondelete="CASCADE"),
        sa.UniqueConstraint("created_by", "request_key"),
        sa.CheckConstraint("kind = 'copilot'", name="ck_workspace_thread_kind"),
        sa.CheckConstraint("title IS NULL OR length(btrim(title)) > 0", name="ck_workspace_thread_title"),
        sa.CheckConstraint("(request_key IS NULL) = (request_hash IS NULL)", name="ck_workspace_thread_request"),
    )
    op.create_index("ix_workspace_threads_project_updated", "workspace_threads",
                    ["project_id", sa.text("updated_at DESC"), "id"],
                    postgresql_where=sa.text("deleted_at IS NULL"))
    op.create_table(
        "workspace_messages",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("thread_id", sa.Uuid(), sa.ForeignKey("workspace_threads.id", ondelete="CASCADE"), nullable=False),
        sa.Column("author_id", sa.Integer(), sa.ForeignKey("users.id", deferrable=True, initially="DEFERRED"), nullable=False),
        sa.Column("seq", sa.BigInteger(), nullable=False),
        sa.Column("request_key", sa.String(38), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("input_json", JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("thread_id", "seq"),
        sa.UniqueConstraint("author_id", "request_key", "revision"),
        sa.CheckConstraint("seq >= 1 AND revision BETWEEN 1 AND 20", name="ck_workspace_message_sequence"),
        sa.CheckConstraint("jsonb_typeof(input_json) = 'object'", name="ck_workspace_message_input"),
    )


def downgrade():
    op.execute("LOCK TABLE workspace_threads, workspace_messages IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM workspace_threads)")):
        raise RuntimeError("cannot discard saved Workspace threads")
    op.drop_table("workspace_messages")
    op.drop_table("workspace_threads")
