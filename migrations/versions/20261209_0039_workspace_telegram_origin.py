"""Reference authorized Telegram-origin conversations without copying history."""

from alembic import op
import sqlalchemy as sa


revision = "20261209_0039"
down_revision = "20261209_0038"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "workspace_telegram_origins",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("thread_id", sa.Uuid(), sa.ForeignKey("workspace_threads.id", ondelete="CASCADE"),
                  unique=True, nullable=False),
        sa.Column("source_conversation_id", sa.String(128), sa.ForeignKey("conversations.user_id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("source_public_id", sa.String(24), nullable=False),
        sa.Column("source_author_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("write_grant_version", sa.Uuid(), nullable=False),
        sa.Column("accepted_through_id", sa.Integer(), nullable=False),
    )


def downgrade():
    op.execute("LOCK TABLE workspace_telegram_origins IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM workspace_telegram_origins)")):
        raise RuntimeError("cannot discard saved Telegram source references")
    op.drop_table("workspace_telegram_origins")
