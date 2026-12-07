"""Permit a single NULL-to-verified Telegram identity assignment."""
import sqlalchemy as sa
from alembic import op

revision = "20261130_0026"
down_revision = "20261130_0025"
branch_labels = None
depends_on = None

IMMUTABLE = """
    RAISE EXCEPTION 'users.telegram_id is immutable'
        USING ERRCODE = 'restrict_violation';
"""


def configure_guard(allowed):
    op.execute(f"""
        CREATE OR REPLACE FUNCTION users_telegram_id_immutable() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            {allowed}
            {IMMUTABLE}
        END
        $$
    """)


def upgrade():
    op.add_column("account_link_challenges", sa.Column("first_telegram_actor", sa.BigInteger()))
    op.create_check_constraint(
        "ck_link_challenge_first_telegram", "account_link_challenges",
        "first_telegram_actor IS NULL OR (direction = 'email' AND first_telegram_actor > 0 "
        "AND telegram_user_id IS NULL AND email_user_id IS NOT NULL)",
    )
    op.create_table(
        "first_telegram_attachments",
        sa.Column("user_id", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("telegram_id", sa.BigInteger(), nullable=False, unique=True),
        sa.Column("activated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.ForeignKeyConstraint(
            ["user_id", "telegram_id"], ["users.id", "users.telegram_id"],
            name="fk_first_telegram_attachment_owner", ondelete="CASCADE", deferrable=True, initially="DEFERRED",
        ),
        sa.CheckConstraint("telegram_id > 0", name="ck_first_telegram_attachment_actor"),
    )
    configure_guard("""
        IF OLD.telegram_id IS NULL AND NEW.telegram_id IS NOT NULL
           AND EXISTS (SELECT 1 FROM first_telegram_attachments a
             WHERE a.user_id = NEW.id AND a.telegram_id = NEW.telegram_id AND a.revoked_at IS NULL)
           AND EXISTS (SELECT 1 FROM external_identities e JOIN email_credentials c
             ON c.identity_provider = e.provider AND c.email = e.subject
             WHERE e.user_id = NEW.id AND NOT c.telegram_attachment) THEN
            RETURN NEW;
        END IF;
    """)
    op.execute("""
        CREATE TRIGGER users_mirror_first_telegram_attachment AFTER UPDATE OF telegram_id ON users
        FOR EACH ROW WHEN (OLD.telegram_id IS NULL AND NEW.telegram_id IS NOT NULL)
        EXECUTE FUNCTION external_identities_mirror_telegram()
    """)


def downgrade():
    op.execute("LOCK TABLE users, account_link_challenges, first_telegram_attachments IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text(
        "SELECT EXISTS (SELECT FROM first_telegram_attachments) "
        "OR EXISTS (SELECT FROM account_link_challenges WHERE first_telegram_actor IS NOT NULL)"
    )):
        raise RuntimeError("First Telegram attachment downgrade refused while attachment state exists")
    op.execute("DROP TRIGGER users_mirror_first_telegram_attachment ON users")
    configure_guard("")
    op.drop_table("first_telegram_attachments")
    op.drop_constraint("ck_link_challenge_first_telegram", "account_link_challenges", type_="check")
    op.drop_column("account_link_challenges", "first_telegram_actor")
