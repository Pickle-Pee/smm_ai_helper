"""Store an explicit Web-brand choice per active account link."""
import sqlalchemy as sa
from alembic import op

revision = "20261130_0024"
down_revision = "20261130_0023"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "linked_telegram_brand_selections",
        sa.Column("link_id", sa.Uuid(), sa.ForeignKey("account_links.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
    )
    op.create_index("ix_linked_telegram_brand_selections_project_id", "linked_telegram_brand_selections", ["project_id"])


def downgrade():
    op.execute("LOCK TABLE linked_telegram_brand_selections IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM linked_telegram_brand_selections)")):
        raise RuntimeError("Remove saved Telegram brand selections before downgrading")
    op.drop_table("linked_telegram_brand_selections")
