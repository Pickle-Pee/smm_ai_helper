"""Store task provenance and single-principal brand selection."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "20261130_0027"
down_revision = "20261130_0026"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("task_sessions", sa.Column("web_brand_reference", JSONB()))
    op.create_table(
        "principal_telegram_brand_selections",
        sa.Column("owner_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"),
                  primary_key=True, autoincrement=False),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("proof_key", sa.String(96), nullable=False),
    )
    op.create_index("ix_principal_telegram_brand_selections_project_id", "principal_telegram_brand_selections", ["project_id"])


def downgrade():
    op.execute("LOCK TABLE task_sessions, principal_telegram_brand_selections IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text(
        "SELECT EXISTS (SELECT FROM principal_telegram_brand_selections) "
        "OR EXISTS (SELECT FROM task_sessions WHERE web_brand_reference IS NOT NULL)"
    )):
        raise RuntimeError("Web brand admission downgrade refused while selections or task references exist")
    op.drop_table("principal_telegram_brand_selections")
    op.drop_column("task_sessions", "web_brand_reference")
