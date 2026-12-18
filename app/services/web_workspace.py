"""Project-scoped thread projections. The request owner and scope come from the server."""
import base64
import hashlib
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import and_, func, or_, select
from sqlalchemy.dialects.postgresql import insert

from app import web_workspace_dto as dto
from app.models import Membership, Organization, Project, User, WorkspaceMessage, WorkspaceThread
from app.services import organizations
from app.web_project_dto import UserRef
from app.web_security import WebFailure


async def project_access(db, uid, project_id, minimum, *, lock=False):
    query = (organizations.active_query(uid)
             .join(Project, Project.org_id == Organization.id)
             .where(Project.id == project_id)
             .with_only_columns(Organization.id.label("org_id"), Membership.role, Project.status))
    if lock:
        query = query.with_for_update(read=True, of=(Membership, Organization, Project))
    row = (await db.execute(query)).one_or_none()
    if row is None:
        raise WebFailure(404, "not_found")
    if organizations.ROLE_LEVEL[row.role] < organizations.ROLE_LEVEL[minimum]:
        raise WebFailure(403, "forbidden")
    return row


def author_view(user, viewer):
    return UserRef(id=user.id, display_name=user.first_name or user.username or None, is_self=user.id == viewer)


def summary_query(*, include_removed=False):
    last_seq = (select(func.coalesce(func.max(WorkspaceMessage.seq), 0))
                .where(WorkspaceMessage.thread_id == WorkspaceThread.id)
                .correlate(WorkspaceThread).scalar_subquery())
    query = select(WorkspaceThread, User, last_seq).join(User, User.id == WorkspaceThread.created_by)
    if not include_removed:
        query = query.where(WorkspaceThread.deleted_at.is_(None))
    return query


def summary(row, viewer):
    thread, author, last_seq = row
    return dto.Thread(id=thread.id, org_id=thread.org_id, project_id=thread.project_id, kind=thread.kind,
                      title=thread.title or "Новый диалог", created_by=author_view(author, viewer),
                      created_at=thread.created_at, updated_at=thread.updated_at, last_seq=last_seq)


async def thread_row(db, uid, thread_id, *, include_removed=False):
    permitted_org = organizations.active_query(uid).with_only_columns(Organization.id)
    row = (await db.execute(summary_query(include_removed=include_removed).where(
        WorkspaceThread.id == thread_id, WorkspaceThread.org_id.in_(permitted_org)))).one_or_none()
    if row is None:
        raise WebFailure(404, "not_found")
    return row


async def get_thread(db, uid, thread_id):
    return summary(await thread_row(db, uid, thread_id), uid)


async def create_thread(db, uid, project_id, body, key):
    scope = await project_access(db, uid, project_id, "editor", lock=True)
    if body.kind != "copilot" or scope.status == "archived":
        raise WebFailure(403, "feature_disabled")
    fingerprint = hashlib.sha256(f"{project_id}|{body.model_dump_json(exclude_unset=True)}".encode()).hexdigest() if key else None
    stmt = insert(WorkspaceThread).values(id=uuid4(), org_id=scope.org_id, project_id=project_id,
                                          created_by=uid, kind=body.kind, title=body.title,
                                          request_key=key, request_hash=fingerprint)
    thread_id = await db.scalar(stmt.on_conflict_do_nothing(
        index_elements=[WorkspaceThread.created_by, WorkspaceThread.request_key]).returning(WorkspaceThread.id))
    if thread_id is not None:
        return await get_thread(db, uid, thread_id), True
    previous = await db.scalar(select(WorkspaceThread).where(WorkspaceThread.created_by == uid,
                               WorkspaceThread.project_id == project_id, WorkspaceThread.request_key == key))
    if previous is None or previous.request_hash != fingerprint:
        raise WebFailure(409, "idempotency_conflict")
    if previous.deleted_at is not None:
        raise WebFailure(404, "not_found")
    return await get_thread(db, uid, previous.id), False


def decode_cursor(cursor):
    try:
        stamp, identifier = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode().split("|")
        time, thread_id = datetime.fromisoformat(stamp), UUID(identifier)
        if time.tzinfo is None:
            raise ValueError("Cursor requires a timezone")
        return time, thread_id
    except (ValueError, UnicodeError):
        raise WebFailure(422, "invalid_request") from None


async def list_threads(db, uid, project_id, limit, cursor):
    scope = await project_access(db, uid, project_id, "viewer", lock=not db.info.get("recovery_read"))
    query = summary_query().where(WorkspaceThread.project_id == project_id, WorkspaceThread.org_id == scope.org_id)
    if cursor:
        stamp, thread_id = decode_cursor(cursor)
        query = query.where(or_(WorkspaceThread.updated_at < stamp,
                                and_(WorkspaceThread.updated_at == stamp, WorkspaceThread.id > thread_id)))
    rows = (await db.execute(query.order_by(WorkspaceThread.updated_at.desc(), WorkspaceThread.id).limit(limit + 1))).all()
    items = [summary(row, uid) for row in rows[:limit]]
    following = None
    if len(rows) > limit:
        last = items[-1]
        following = base64.urlsafe_b64encode(f"{last.updated_at.isoformat()}|{last.id}".encode()).decode().rstrip("=")
    return dto.ThreadList(items=items, next_cursor=following)
