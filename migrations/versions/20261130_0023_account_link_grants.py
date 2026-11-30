"""Reversible grants for two existing principals, without ownership rewrites."""
from alembic import op
import sqlalchemy as sa

revision = "20261130_0023"
down_revision = "20261122_0022"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE account_links (
            id UUID PRIMARY KEY,
            email_user_id INTEGER NOT NULL REFERENCES users(id),
            telegram_user_id INTEGER NOT NULL REFERENCES users(id),
            created_at TIMESTAMPTZ NOT NULL,
            revoked_at TIMESTAMPTZ,
            CONSTRAINT ck_account_link_distinct_owners CHECK (email_user_id <> telegram_user_id)
        )
    """)
    op.execute("""
        CREATE TABLE active_account_links (
            user_id INTEGER PRIMARY KEY REFERENCES users(id),
            link_id UUID NOT NULL REFERENCES account_links(id)
        )
    """)
    op.create_index("ix_active_account_links_link", "active_account_links", ["link_id"])
    op.execute("""
        CREATE TABLE account_link_challenges (
            token_hash VARCHAR(64) PRIMARY KEY,
            direction VARCHAR(8) NOT NULL,
            email_user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
            telegram_user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
            email_session_id BIGINT REFERENCES web_sessions(id) ON DELETE CASCADE,
            password_at TIMESTAMPTZ,
            created_at TIMESTAMPTZ NOT NULL,
            expires_at TIMESTAMPTZ NOT NULL,
            previewed_at TIMESTAMPTZ,
            consumed_at TIMESTAMPTZ,
            CONSTRAINT ck_link_challenge_direction CHECK (direction IN ('email', 'telegram')),
            CONSTRAINT ck_link_challenge_ttl CHECK
                (created_at < expires_at AND expires_at <= created_at + interval '10 minutes'),
            CONSTRAINT ck_link_challenge_email_proof CHECK
                ((email_user_id IS NULL) = (email_session_id IS NULL)
                 AND (email_user_id IS NULL) = (password_at IS NULL))
        )
    """)
    op.create_index("ix_account_link_challenges_expiry", "account_link_challenges", ["expires_at"])


def downgrade():
    op.execute("LOCK TABLE account_links, active_account_links, account_link_challenges IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text(
        "SELECT EXISTS (SELECT FROM account_links) OR EXISTS (SELECT FROM account_link_challenges)"
    )):
        raise RuntimeError("LINK-01 downgrade refused while link audit records or challenges exist")
    op.drop_table("account_link_challenges")
    op.drop_table("active_account_links")
    op.drop_table("account_links")
