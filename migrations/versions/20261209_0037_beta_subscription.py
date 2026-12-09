"""Persist provider-independent beta subscription and member grants."""
from alembic import op
import sqlalchemy as sa

revision = "20261209_0037"
down_revision = "20261209_0035"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("organization_entitlements", sa.Column("require_member_beta", sa.Boolean(),
                                                          nullable=False, server_default=sa.false()))
    op.add_column("workspace_provider_usage", sa.Column("origin_channel", sa.String(8),
                                                         nullable=False, server_default="web"))
    op.add_column("workspace_provider_usage", sa.Column("execution_route", sa.String(128)))
    op.create_check_constraint("ck_workspace_usage_channel", "workspace_provider_usage",
                               "origin_channel IN ('web', 'telegram')")
    op.create_table(
        "organization_subscriptions",
        sa.Column("org_id", sa.Uuid(), sa.ForeignKey("organizations.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("plan", sa.String(32), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("revision", sa.BigInteger(), nullable=False),
        sa.Column("last_command_id", sa.Uuid(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("plan = 'beta'", name="ck_subscription_plan"),
        sa.CheckConstraint("state IN ('active', 'paused', 'ended')", name="ck_subscription_state"),
        sa.CheckConstraint("revision >= 1", name="ck_subscription_revision"),
    )
    op.create_table(
        "organization_member_beta_grants",
        sa.Column("org_id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Integer(), primary_key=True),
        sa.Column("membership_version", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(["org_id", "user_id"], ["memberships.org_id", "memberships.user_id"],
                                ondelete="CASCADE"),
        sa.CheckConstraint("membership_version >= 1", name="ck_beta_grant_membership_version"),
    )


def downgrade():
    op.execute("LOCK TABLE organization_entitlements, workspace_provider_usage, organization_subscriptions, "
               "organization_member_beta_grants IN ACCESS EXCLUSIVE MODE")
    populated = op.get_bind().scalar(sa.text("""
        SELECT EXISTS (SELECT 1 FROM organization_subscriptions)
            OR EXISTS (SELECT 1 FROM organization_member_beta_grants)
            OR EXISTS (SELECT 1 FROM organization_entitlements WHERE require_member_beta)
            OR EXISTS (SELECT 1 FROM workspace_provider_usage WHERE execution_route IS NOT NULL OR origin_channel <> 'web')
    """))
    if populated:
        raise RuntimeError("cannot discard beta subscriptions, grants or usage attribution")
    op.drop_table("organization_member_beta_grants")
    op.drop_table("organization_subscriptions")
    op.drop_constraint("ck_workspace_usage_channel", "workspace_provider_usage", type_="check")
    op.drop_column("workspace_provider_usage", "execution_route")
    op.drop_column("workspace_provider_usage", "origin_channel")
    op.drop_column("organization_entitlements", "require_member_beta")
