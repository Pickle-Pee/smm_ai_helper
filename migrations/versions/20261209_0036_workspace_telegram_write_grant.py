"""Explicit Telegram write opt-in, independent from permission to read."""

from alembic import op
import sqlalchemy as sa


revision = "20261209_0036"
down_revision = "20261209_0034"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("workspace_telegram_shares", sa.Column("write_grant_version", sa.Uuid(), nullable=True))
    op.create_table(
        "workspace_telegram_deliveries",
        sa.Column("telegram_actor_id", sa.BigInteger(), primary_key=True),
        sa.Column("telegram_message_id", sa.BigInteger(), primary_key=True),
        sa.Column("message_id", sa.Uuid(), sa.ForeignKey("workspace_messages.id", ondelete="CASCADE"),
                  nullable=False, unique=True),
        sa.CheckConstraint("telegram_actor_id > 0 AND telegram_message_id > 0", name="ck_workspace_telegram_delivery_identity"),
    )


def downgrade():
    op.execute("LOCK TABLE workspace_telegram_deliveries IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM workspace_telegram_deliveries)")):
        raise RuntimeError("cannot discard saved Telegram delivery provenance")
    op.drop_table("workspace_telegram_deliveries")
    op.drop_column("workspace_telegram_shares", "write_grant_version")
