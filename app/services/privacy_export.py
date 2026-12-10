"""Bounded export of account-owned Web data without internal records."""

from typing import Literal
from uuid import UUID

from sqlalchemy import and_, select

from app.models import (
    ExternalIdentity, Membership, Organization, Project, ProjectDocument, ProjectDocumentRevision,
    User, WorkspaceMessage, WorkspaceThread,
)
from app.web_shared_history_model import WorkspaceTelegramOrigin

ExportSection = Literal["profile", "projects", "documents", "history"]


async def account_export(db, user_id: int, section: ExportSection, after: UUID | None):
    if section == "profile":
        profile = (await db.execute(select(User.first_name, User.last_name, User.created_at)
                                    .where(User.id == user_id))).mappings().one()
        identities = (await db.execute(select(ExternalIdentity.provider, ExternalIdentity.subject,
                                               ExternalIdentity.verified_at)
                                      .where(ExternalIdentity.user_id == user_id)
                                      .order_by(ExternalIdentity.id)
                                      .limit(50))).mappings().all()
        return [{**profile, "identities": [dict(row) for row in identities]}], None

    personal = select(Organization.id).join(Membership, Membership.org_id == Organization.id).where(
        Organization.kind == "personal", Organization.personal_user_id == user_id,
        Organization.deleted_at.is_(None), Membership.user_id == user_id, Membership.revoked_at.is_(None),
        Membership.role == "owner",
    )
    if section == "projects":
        key = Project.id
        query = select(key, Project.name, Project.status, Project.created_at, Project.updated_at).where(
            Project.org_id.in_(personal), Project.created_by == user_id,
        )
    elif section == "documents":
        key = ProjectDocument.id
        query = select(key, ProjectDocument.project_id, ProjectDocument.title, ProjectDocument.version,
                       ProjectDocumentRevision.markdown, ProjectDocument.updated_at).join(
            ProjectDocumentRevision, and_(ProjectDocumentRevision.document_id == key,
                                          ProjectDocumentRevision.version == ProjectDocument.version),
        ).where(ProjectDocument.org_id.in_(personal), ProjectDocument.created_by == user_id,
                ProjectDocumentRevision.created_by == user_id, ProjectDocument.deleted_at.is_(None))
    else:
        key = WorkspaceMessage.id
        query = select(key, WorkspaceMessage.thread_id, WorkspaceThread.title,
                       WorkspaceMessage.input_json["message"].astext.label("message"),
                       WorkspaceMessage.created_at).join(WorkspaceThread).where(
            WorkspaceThread.org_id.in_(personal), WorkspaceMessage.author_id == user_id,
            ~select(WorkspaceTelegramOrigin.id).where(WorkspaceTelegramOrigin.thread_id == WorkspaceThread.id).exists(),
            WorkspaceThread.deleted_at.is_(None),
        )
    page_size = 20
    if after is not None:
        query = query.where(key > after)
    rows = (await db.execute(query.order_by(key).limit(page_size + 1))).mappings().all()
    return [dict(row) for row in rows[:page_size]], rows[page_size - 1]["id"] if len(rows) > page_size else None
