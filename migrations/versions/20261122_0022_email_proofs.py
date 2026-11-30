"""Purpose-bound email proofs and session proof classification."""
import sqlalchemy as sa
from alembic import op

revision = "20261122_0022"
down_revision = "20261122_0021"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("web_sessions", sa.Column("proof_method", sa.String(8), server_default="telegram", nullable=False))
    op.create_check_constraint("ck_web_session_proof_method", "web_sessions", "proof_method IN ('telegram', 'email')")
    op.create_index("ix_web_sessions_user_id", "web_sessions", ["user_id"])
    op.create_table(
        "email_auth_proofs",
        sa.Column("token_hash", sa.String(64), primary_key=True),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("email", sa.String(254), nullable=False),
        sa.Column("browser_hash", sa.String(64)),
        sa.Column("display_name", sa.String(120)),
        sa.Column("credential_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "(kind = 'verify' AND browser_hash IS NOT NULL AND display_name IS NOT NULL AND credential_at IS NULL) "
            "OR (kind = 'reset' AND browser_hash IS NULL AND display_name IS NULL AND credential_at IS NOT NULL)",
            name="ck_email_proof_purpose",
        ),
        sa.CheckConstraint("created_at < expires_at AND expires_at <= created_at + interval '30 minutes'",
                           name="ck_email_proof_ttl"),
    )
    op.create_index("ix_email_auth_proof_expiry", "email_auth_proofs", ["expires_at"])


def downgrade():
    op.execute("LOCK TABLE email_auth_proofs, web_sessions IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text(
        "SELECT EXISTS (SELECT FROM email_auth_proofs) OR EXISTS (SELECT FROM web_sessions WHERE proof_method = 'email')"
    )):
        raise RuntimeError("AUTH-02 downgrade refused while email proofs or sessions exist")
    op.drop_table("email_auth_proofs")
    op.drop_index("ix_web_sessions_user_id", table_name="web_sessions")
    op.drop_constraint("ck_web_session_proof_method", "web_sessions", type_="check")
    op.drop_column("web_sessions", "proof_method")
