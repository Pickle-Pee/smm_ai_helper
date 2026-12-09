"""Internal aggregate product activity from retained, first-party records."""
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    AccountLink, EmailAuthProof, ExternalIdentity, Project, ProjectBrand, ProjectDocument,
    WebSession, WorkspaceMessage, WorkspaceResultSnapshot,
)


def in_window(value, start, end):
    return value >= start, value < end


def first_retained(query, subject, timestamp, start, end):
    firsts = query.with_only_columns(func.min(timestamp).label("first_at")).group_by(subject).subquery()
    return select(func.count()).select_from(firsts).where(*in_window(firsts.c.first_at, start, end))


async def activity_totals(db: AsyncSession, start: datetime, end: datetime) -> dict[str, int]:
    """Use a half-open interval. No subject IDs or payloads are returned."""
    if start.utcoffset() is None or end.utcoffset() is None or start >= end:
        raise ValueError("a non-empty timezone-aware activity window is required")
    sessions = select(
        WebSession.created_at,
        func.row_number().over(partition_by=WebSession.user_id, order_by=(WebSession.created_at, WebSession.id)).label("n"),
    ).where(WebSession.created_at < end).subquery()
    results = WorkspaceResultSnapshot
    completed_at = func.coalesce(results.source_completed_at, results.created_at)
    successful = select(results.id).join(WorkspaceMessage, WorkspaceMessage.id == results.request_id).where(
        results.state.in_(("completed", "completed_with_limitations")),
    )
    projections = {
        "registration_requests_retained": select(func.count()).select_from(EmailAuthProof).where(
            EmailAuthProof.kind == "verify", *in_window(EmailAuthProof.created_at, start, end)),
        "emails_verified": select(func.count()).select_from(ExternalIdentity).where(
            ExternalIdentity.provider == "email", *in_window(ExternalIdentity.verified_at, start, end)),
        "first_projects": first_retained(select(Project.id).where(Project.default_for_user.is_(None)),
                                        Project.created_by, Project.created_at, start, end),
        "configured_brands_updated": select(func.count()).select_from(ProjectBrand).where(
            func.length(func.btrim(ProjectBrand.product_description)) > 0,
            *in_window(ProjectBrand.updated_at, start, end)),
        "first_ai_requests": first_retained(select(WorkspaceMessage.id), WorkspaceMessage.author_id,
                                           WorkspaceMessage.created_at, start, end),
        "first_successful_results": first_retained(successful, WorkspaceMessage.author_id, completed_at, start, end),
        "first_documents": first_retained(select(ProjectDocument.id), ProjectDocument.created_by,
                                         ProjectDocument.created_at, start, end),
        "account_links_created": select(func.count()).select_from(AccountLink).where(
            *in_window(AccountLink.created_at, start, end)),
        "returning_sessions_retained": select(func.count()).select_from(sessions).where(
            sessions.c.n > 1, *in_window(sessions.c.created_at, start, end)),
        "saved_request_failures": select(func.count()).select_from(results).where(
            results.state == "failed", *in_window(completed_at, start, end)),
    }
    statement = select(*(query.scalar_subquery().label(name) for name, query in projections.items()))
    return dict((await db.execute(statement)).mappings().one())
