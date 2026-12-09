"""Store an explicit opt-in for Telegram to read one Web Workspace thread."""

from alembic import op
import sqlalchemy as sa


revision = "20261209_0032"
down_revision = "20261208_0030"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "workspace_telegram_shares",
        sa.Column("thread_id", sa.Uuid(), sa.ForeignKey("workspace_threads.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("owner_id", sa.BigInteger(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("proof_key", sa.String(100), nullable=False),
    )


def downgrade():
    op.drop_table("workspace_telegram_shares")
