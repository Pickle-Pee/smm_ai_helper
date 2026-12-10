"""Add a production spending envelope, initially closed."""

import sqlalchemy as sa
from alembic import op

revision = "20261210_0041"
down_revision = "20261209_0040"
branch_labels = None
depends_on = None


def upgrade():
    budget = op.create_table(
        "provider_spend_budgets",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("limit_microusd", sa.BigInteger(), nullable=False),
        sa.Column("held_microusd", sa.BigInteger(), nullable=False),
        sa.Column("charged_microusd", sa.BigInteger(), nullable=False),
        sa.Column("blocked", sa.Boolean(), nullable=False),
        sa.CheckConstraint(
            "id = 1 AND limit_microusd >= 0 AND held_microusd >= 0 AND charged_microusd >= 0",
            name="ck_provider_spend_budget_amounts",
        ),
    )
    op.bulk_insert(budget, [dict(id=1, limit_microusd=0, held_microusd=0, charged_microusd=0, blocked=False)])
    op.create_table(
        "provider_spend_reservations",
        sa.Column("call_id", sa.Uuid(), primary_key=True),
        sa.Column("kind", sa.String(5), nullable=False),
        sa.Column("model", sa.String(120), nullable=False),
        sa.Column("max_microusd", sa.BigInteger(), nullable=False),
        sa.Column("input_rate", sa.BigInteger()),
        sa.Column("output_rate", sa.BigInteger()),
        sa.Column("charged_microusd", sa.BigInteger()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "max_microusd > 0 AND (charged_microusd IS NULL OR charged_microusd >= 0)",
            name="ck_provider_spend_reservation_amounts",
        ),
    )


def downgrade():
    op.execute("LOCK TABLE provider_spend_budgets, provider_spend_reservations IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text(
        "SELECT EXISTS (SELECT 1 FROM provider_spend_reservations) "
        "OR EXISTS (SELECT 1 FROM provider_spend_budgets WHERE limit_microusd > 0 OR blocked)"
    )):
        raise RuntimeError("an initialized provider spending envelope cannot be discarded")
    op.drop_table("provider_spend_reservations")
    op.drop_table("provider_spend_budgets")
