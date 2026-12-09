"""Persist transactional auth email delivery in the existing worker."""

from alembic import op
import sqlalchemy as sa

revision = "20261209_0040"
down_revision = "20261209_0039"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "email_delivery_jobs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("proof_hash", sa.String(64), sa.ForeignKey("email_auth_proofs.token_hash", ondelete="CASCADE"),
                  nullable=False, unique=True),
        sa.Column("state", sa.String(12), nullable=False),
        sa.Column("ciphertext", sa.LargeBinary()),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.Column("failure", sa.String(32)),
        sa.CheckConstraint(
            "(state = 'pending' AND ciphertext IS NOT NULL AND lease_until IS NULL) "
            "OR (state IN ('preparing', 'sending') AND ciphertext IS NOT NULL AND lease_until IS NOT NULL) "
            "OR (state IN ('accepted', 'rejected', 'unknown', 'expired', 'exhausted', 'suppressed') "
            "AND ciphertext IS NULL AND lease_until IS NULL)",
            name="ck_email_delivery_state",
        ),
        sa.CheckConstraint("attempts BETWEEN 0 AND 4", name="ck_email_delivery_attempts"),
    )
    op.create_index("ix_email_delivery_due", "email_delivery_jobs", ["state", "available_at"])


def downgrade():
    op.execute("LOCK TABLE email_delivery_jobs IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM email_delivery_jobs WHERE ciphertext IS NOT NULL)")):
        raise RuntimeError("cannot discard outstanding authentication email deliveries")
    op.drop_table("email_delivery_jobs")
