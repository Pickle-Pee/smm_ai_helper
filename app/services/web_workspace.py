"""Project-scoped thread projections. The request owner and scope come from the server."""
import base64
import hashlib
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import and_, exists, func, or_, select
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


def summary_query():
    last_seq = (select(func.coalesce(func.max(WorkspaceMessage.seq), 0))
                .where(WorkspaceMessage.thread_id == WorkspaceThread.id)
                .correlate(WorkspaceThread).scalar_subquery())
    return (select(WorkspaceThread, User, last_seq)
            .join(User, User.id == WorkspaceThread.created_by)
            .where(WorkspaceThread.deleted_at.is_(None)))


def summary(row, viewer):
    thread, author, last_seq = row
    return dto.Thread(id=thread.id, org_id=thread.org_id, project_id=thread.project_id, kind=thread.kind,
                      title=thread.title or "Новый диалог", created_by=author_view(author, viewer),
                      created_at=thread.created_at, updated_at=thread.updated_at, last_seq=last_seq)


async def thread_row(db, uid, thread_id):
    permitted_org = organizations.active_query(uid).with_only_columns(Organization.id)
    row = (await db.execute(summary_query().where(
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
    scope = await project_access(db, uid, project_id, "viewer", lock=True)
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


async def list_messages(db, uid, thread_id, limit, before, after):
    row = await thread_row(db, uid, thread_id)
    # Hold the same active membership until the message query completes.
    await project_access(db, uid, row[0].project_id, "viewer", lock=True)
    if before is not None and after is not None:
        raise WebFailure(422, "invalid_request")
    newer = WorkspaceMessage.__table__.alias("newer_revision")
    latest = ~exists(select(1).where(
        newer.c.thread_id == WorkspaceMessage.thread_id, newer.c.author_id == WorkspaceMessage.author_id,
        newer.c.request_key == WorkspaceMessage.request_key, newer.c.revision > WorkspaceMessage.revision))
    query = (select(WorkspaceMessage, User, latest).join(User, User.id == WorkspaceMessage.author_id)
             .where(WorkspaceMessage.thread_id == thread_id))
    if after is not None:
        query = query.where(WorkspaceMessage.seq > after).order_by(WorkspaceMessage.seq)
    else:
        if before is not None:
            query = query.where(WorkspaceMessage.seq < before)
        query = query.order_by(WorkspaceMessage.seq.desc())
    rows = (await db.execute(query.limit(limit))).all()
    if after is None:
        rows.reverse()
    items = [dto.UserMessage(id=message.id, thread_id=thread_id, seq=message.seq,
                            created_at=message.created_at, author=author_view(author, uid),
                            request_key=message.request_key, revision=message.revision, is_latest_revision=is_latest,
                            text=message.input_json["message"], input=message.input_json)
             for message, author, is_latest in rows]
    previous = None
    if items and await db.scalar(select(exists().where(
        WorkspaceMessage.thread_id == thread_id, WorkspaceMessage.seq < items[0].seq))):
        previous = items[0].seq
    return dto.ThreadMessagesPage(thread=summary(row, uid), items=items, prev_before_seq=previous)
