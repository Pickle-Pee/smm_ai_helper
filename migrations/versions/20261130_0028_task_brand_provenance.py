"""Keep selected Web brand provenance with completed Telegram tasks."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB


revision = "20261130_0028"
down_revision = "20261130_0027"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("tasks", sa.Column("web_brand_reference", JSONB(none_as_null=True), nullable=True))


def downgrade():
    op.execute("LOCK TABLE tasks IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().execute(sa.text("SELECT EXISTS (SELECT 1 FROM tasks WHERE web_brand_reference IS NOT NULL)")).scalar():
        raise RuntimeError("cannot discard saved task Web brand provenance")
    op.drop_column("tasks", "web_brand_reference")
