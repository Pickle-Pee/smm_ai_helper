"""Store scoped Workspace provider usage and beta entitlements."""
from alembic import op
import sqlalchemy as sa


revision = "20261209_0035"
down_revision = "20261209_0034"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "organization_entitlements",
        sa.Column("org_id", sa.Uuid(), sa.ForeignKey("organizations.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("daily_requests", sa.Integer()),
        sa.Column("daily_images", sa.Integer()),
        sa.CheckConstraint("daily_requests IS NULL OR daily_requests >= 0", name="ck_entitlement_requests"),
        sa.CheckConstraint("daily_images IS NULL OR daily_images >= 0", name="ck_entitlement_images"),
    )
    op.create_table(
        "workspace_provider_usage",
        sa.Column("call_id", sa.String(32), primary_key=True),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("requested_model", sa.String(128)),
        sa.Column("actual_model", sa.String(128)),
        sa.Column("run_id", sa.String(128)),
        sa.Column("execution_id", sa.String(128)),
        sa.Column("input_tokens", sa.Integer()),
        sa.Column("output_tokens", sa.Integer()),
        sa.Column("cached_input_tokens", sa.Integer()),
        sa.Column("image_outputs", sa.Integer()),
        sa.Column("state", sa.String(24), nullable=False, server_default="started"),
        sa.Column("http_status", sa.Integer()),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.ForeignKeyConstraint(["project_id", "org_id"], ["projects.id", "projects.org_id"], ondelete="CASCADE"),
        sa.CheckConstraint("kind IN ('text','image')", name="ck_workspace_usage_kind"),
    )
    op.create_index("ix_workspace_usage_org_started", "workspace_provider_usage", ["org_id", "started_at"])


def downgrade():
    op.execute("LOCK TABLE organization_entitlements, workspace_provider_usage IN ACCESS EXCLUSIVE MODE")
    for table in ("organization_entitlements", "workspace_provider_usage"):
        if op.get_bind().scalar(sa.text(f"SELECT EXISTS (SELECT 1 FROM {table})")):
            raise RuntimeError("cannot discard Workspace entitlements or usage history")
    op.drop_table("workspace_provider_usage")
    op.drop_table("organization_entitlements")
