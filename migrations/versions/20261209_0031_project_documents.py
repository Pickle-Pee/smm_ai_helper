"""Store project documents and immutable user revisions."""
from alembic import op
import sqlalchemy as sa


revision = "20261209_0031"
down_revision = "20261208_0030"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "project_documents",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("created_by", sa.BigInteger(), sa.ForeignKey("users.id", deferrable=True, initially="DEFERRED"),
                  nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("version", sa.BigInteger(), nullable=False, server_default=sa.text("1")),
        sa.Column("request_key", sa.Uuid(), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("source_result_id", sa.Uuid()),
        sa.Column("source_payload_sha256", sa.String(64)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("deleted_at", sa.DateTime(timezone=True)),
        sa.ForeignKeyConstraint(["project_id", "org_id"], ["projects.id", "projects.org_id"], ondelete="CASCADE"),
        sa.UniqueConstraint("created_by", "request_key"),
        sa.CheckConstraint("length(btrim(title)) > 0 AND version >= 1", name="ck_project_documents_current"),
        sa.CheckConstraint("(source_result_id IS NULL) = (source_payload_sha256 IS NULL)",
                           name="ck_project_documents_source"),
    )
    op.create_index("ix_project_documents_project_updated", "project_documents",
                    ["project_id", sa.text("updated_at DESC"), "id"], postgresql_where=sa.text("deleted_at IS NULL"))
    op.create_table(
        "project_document_revisions",
        sa.Column("document_id", sa.Uuid(), sa.ForeignKey("project_documents.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("version", sa.BigInteger(), primary_key=True),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("markdown", sa.Text(), nullable=False),
        sa.Column("created_by", sa.BigInteger(), sa.ForeignKey("users.id", deferrable=True, initially="DEFERRED"),
                  nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("restored_from", sa.BigInteger()),
        sa.ForeignKeyConstraint(["document_id", "restored_from"], ["project_document_revisions.document_id",
                                "project_document_revisions.version"]),
        sa.CheckConstraint("version >= 1 AND (restored_from IS NULL OR restored_from < version)",
                           name="ck_project_document_revisions_version"),
        sa.CheckConstraint("length(btrim(title)) > 0 AND length(markdown) <= 100000",
                           name="ck_project_document_revisions_content"),
    )


def downgrade():
    op.execute("LOCK TABLE project_documents, project_document_revisions IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM project_documents)")):
        raise RuntimeError("cannot discard saved project documents")
    op.drop_table("project_document_revisions")
    op.drop_table("project_documents")
