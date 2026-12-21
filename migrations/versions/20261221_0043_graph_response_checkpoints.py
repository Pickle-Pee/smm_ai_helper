"""Temporary authenticated graph responses. Drain and purge before downgrade."""
from alembic import op
import sqlalchemy as sa


revision = "20261221_0043"
down_revision = "20261221_0042"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "graph_response_checkpoints",
        sa.Column("job_id", sa.String(32), sa.ForeignKey("jobs.job_id", ondelete="CASCADE"), primary_key=True),
        sa.Column("call_id", sa.String(32), nullable=False, unique=True),
        sa.Column("codec", sa.Integer(), nullable=False),
        sa.Column("key_id", sa.String(48), nullable=False),
        sa.Column("nonce", sa.LargeBinary(12), nullable=False),
        sa.Column("ciphertext", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False, index=True),
        sa.CheckConstraint("expires_at > created_at", name="ck_graph_checkpoint_expiry"),
        sa.CheckConstraint("octet_length(ciphertext) BETWEEN 17 AND 524304", name="ck_graph_checkpoint_size"),
    )
    op.execute("REVOKE ALL ON graph_response_checkpoints FROM PUBLIC")


def downgrade():
    op.execute("LOCK TABLE graph_response_checkpoints IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT FROM graph_response_checkpoints)")):
        raise RuntimeError("Drain and purge graph checkpoints before downgrade")
    op.drop_table("graph_response_checkpoints")
