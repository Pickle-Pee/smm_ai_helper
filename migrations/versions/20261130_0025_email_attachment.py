"""Bind mailbox proofs to a fresh Telegram session on an existing owner."""
import sqlalchemy as sa
from alembic import op

revision = "20261130_0025"
down_revision = "20261130_0024"
branch_labels = None
depends_on = None

PREVIOUS_PURPOSE = (
    "(kind = 'verify' AND browser_hash IS NOT NULL AND display_name IS NOT NULL AND credential_at IS NULL) "
    "OR (kind = 'reset' AND browser_hash IS NULL AND display_name IS NULL AND credential_at IS NOT NULL)"
)
ATTACHMENT_PURPOSE = (
    f"(({PREVIOUS_PURPOSE}) AND telegram_session_id IS NULL) "
    "OR (kind = 'attach' AND browser_hash IS NULL AND display_name IS NULL "
    "AND credential_at IS NULL AND telegram_session_id IS NOT NULL)"
)


def upgrade():
    op.add_column("email_credentials", sa.Column("telegram_attachment", sa.Boolean(), server_default=sa.false(), nullable=False))
    op.add_column("email_auth_proofs", sa.Column("telegram_session_id", sa.BigInteger()))
    op.create_foreign_key("fk_email_proof_telegram_session", "email_auth_proofs", "web_sessions",
                          ["telegram_session_id"], ["id"], ondelete="CASCADE")
    op.create_index("ix_email_auth_proofs_telegram_session_id", "email_auth_proofs", ["telegram_session_id"])
    op.drop_constraint("ck_email_proof_purpose", "email_auth_proofs", type_="check")
    op.create_check_constraint("ck_email_proof_purpose", "email_auth_proofs", ATTACHMENT_PURPOSE)


def downgrade():
    op.execute("LOCK TABLE email_credentials, email_auth_proofs IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text(
        "SELECT EXISTS (SELECT FROM email_credentials WHERE telegram_attachment) "
        "OR EXISTS (SELECT FROM email_auth_proofs WHERE kind = 'attach')"
    )):
        raise RuntimeError("Email attachment downgrade refused while attached credentials or proofs exist")
    op.drop_constraint("ck_email_proof_purpose", "email_auth_proofs", type_="check")
    op.create_check_constraint("ck_email_proof_purpose", "email_auth_proofs", PREVIOUS_PURPOSE)
    op.drop_index("ix_email_auth_proofs_telegram_session_id", table_name="email_auth_proofs")
    op.drop_constraint("fk_email_proof_telegram_session", "email_auth_proofs", type_="foreignkey")
    op.drop_column("email_auth_proofs", "telegram_session_id")
    op.drop_column("email_credentials", "telegram_attachment")
