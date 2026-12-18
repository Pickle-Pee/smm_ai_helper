"""Document persistence, scope checks and optimistic writes in the caller's transaction."""
import base64
import hashlib
from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import and_, or_, select
from sqlalchemy.dialects.postgresql import insert

from app import web_document_dto as dto
from app.models import ProjectDocument, ProjectDocumentRevision, WorkspaceResultSnapshot, WorkspaceThread
from app.services import web_workspace, workspace_results
from app.web_security import WebFailure


async def scope(db, uid, project_id, *, write=False):
    access = await web_workspace.project_access(db, uid, project_id, "editor" if write else "viewer",
                                                lock=write or not db.info.get("recovery_read"))
    if write and access.status == "archived":
        raise WebFailure(403, "forbidden")
    return access


def can_edit(access):
    return access.status != "archived" and access.role in {"owner", "editor"}


def summary(row, access, *, recovery=False):
    return dto.DocumentSummary(id=row.id, org_id=row.org_id, project_id=row.project_id, title=row.title,
                               version=row.version, created_by=row.created_by, created_at=row.created_at,
                               updated_at=row.updated_at, can_edit=not recovery and can_edit(access), source_result_id=row.source_result_id,
                               source_payload_sha256=row.source_payload_sha256)


async def read(db, uid, document_id, *, write=False, include_deleted=False):
    project_id = await db.scalar(select(ProjectDocument.project_id).where(ProjectDocument.id == document_id))
    if project_id is None:
        raise WebFailure(404, "not_found")
    access = await scope(db, uid, project_id, write=write)
    query = select(ProjectDocument).where(ProjectDocument.id == document_id, ProjectDocument.org_id == access.org_id)
    if not include_deleted:
        query = query.where(ProjectDocument.deleted_at.is_(None))
    if write:
        query = query.with_for_update()
    row = await db.scalar(query)
    if row is None:
        raise WebFailure(404, "not_found")
    return row, access


async def get_revision(db, row, version):
    revision = await db.get(ProjectDocumentRevision, (row.id, version))
    if revision is None:
        raise WebFailure(404, "not_found")
    return revision


async def detail(db, row, access):
    revision = await get_revision(db, row, row.version)
    return dto.Document(**summary(row, access, recovery=db.info.get("recovery_read")).model_dump(),
                        markdown=revision.markdown)


def revision_view(revision, *, content=False):
    data = dict(version=revision.version, title=revision.title, created_by=revision.created_by,
                created_at=revision.created_at, restored_from=revision.restored_from)
    return dto.Revision(**data, markdown=revision.markdown) if content else dto.RevisionSummary(**data)


async def list_revisions(db, row, limit, before):
    query = select(ProjectDocumentRevision).where(ProjectDocumentRevision.document_id == row.id)
    if before is not None:
        query = query.where(ProjectDocumentRevision.version < before)
    rows = (await db.scalars(query.order_by(ProjectDocumentRevision.version.desc()).limit(limit + 1))).all()
    return dto.RevisionList(items=[revision_view(revision) for revision in rows[:limit]],
                            next_before=rows[limit - 1].version if len(rows) > limit else None)


async def list_documents(db, uid, project_id, limit, cursor, title):
    access = await scope(db, uid, project_id)
    query = select(ProjectDocument).where(ProjectDocument.project_id == project_id,
                                          ProjectDocument.org_id == access.org_id,
                                          ProjectDocument.deleted_at.is_(None))
    if title:
        query = query.where(ProjectDocument.title.icontains(title, autoescape=True))
    if cursor:
        stamp, identifier = web_workspace.decode_cursor(cursor)
        query = query.where(or_(ProjectDocument.updated_at < stamp,
                                and_(ProjectDocument.updated_at == stamp, ProjectDocument.id > identifier)))
    rows = (await db.scalars(query.order_by(ProjectDocument.updated_at.desc(), ProjectDocument.id).limit(limit + 1))).all()
    following = None
    if len(rows) > limit:
        last = rows[limit - 1]
        following = base64.urlsafe_b64encode(f"{last.updated_at.isoformat()}|{last.id}".encode()).decode().rstrip("=")
    return dto.DocumentList(items=[summary(row, access, recovery=db.info.get("recovery_read"))
                                   for row in rows[:limit]], next_cursor=following)


async def source_hash(db, project_id, org_id, result_id):
    snapshot = await db.scalar(select(WorkspaceResultSnapshot)
        .join(WorkspaceThread, WorkspaceThread.id == WorkspaceResultSnapshot.thread_id)
        .where(WorkspaceResultSnapshot.assistant_id == result_id, WorkspaceThread.org_id == org_id,
               WorkspaceThread.project_id == project_id, WorkspaceThread.deleted_at.is_(None))
        .with_for_update(read=True, of=WorkspaceThread))
    if snapshot is None:
        raise WebFailure(404, "not_found")
    if snapshot.state not in {"completed", "completed_with_limitations"}:
        raise WebFailure(409, "result_not_ready")
    if snapshot.kind not in {"CHAT_REPLY", "RUN", "DIRECT_RESULT", "MODULE_RESULT"}:
        raise WebFailure(409, "result_format_unsupported")
    if workspace_results.canonical_hash(snapshot.payload) != snapshot.payload_hash:
        raise WebFailure(503, "result_corrupted")
    workspace_results.decode_snapshot(snapshot)
    return snapshot.payload_hash


async def create(db, uid, project_id, body, key):
    access = await scope(db, uid, project_id, write=True)
    fingerprint = hashlib.sha256(f"{project_id}|{body.model_dump_json()}".encode()).hexdigest()
    existing = select(ProjectDocument).where(ProjectDocument.created_by == uid, ProjectDocument.request_key == key)

    async def replay(row):
        if row.project_id != project_id or row.request_hash != fingerprint:
            raise WebFailure(409, "idempotency_conflict")
        if row.deleted_at is not None:
            raise WebFailure(404, "not_found")
        return await detail(db, row, access), False

    original = await db.scalar(existing)
    if original is not None:
        return await replay(original)
    digest = None
    if body.source_result_id is not None:
        digest = await source_hash(db, project_id, access.org_id, body.source_result_id)
    doc = await db.scalar(insert(ProjectDocument).values(
        id=uuid4(), org_id=access.org_id, project_id=project_id, created_by=uid, title=body.title,
        request_key=key, request_hash=fingerprint, source_result_id=body.source_result_id, source_payload_sha256=digest
    ).on_conflict_do_nothing(index_elements=[ProjectDocument.created_by, ProjectDocument.request_key]).returning(ProjectDocument))
    if doc is None:
        return await replay((await db.scalars(existing)).one())
    db.add(ProjectDocumentRevision(document_id=doc.id, version=1, title=body.title, markdown=body.markdown, created_by=uid))
    await db.flush()
    return await detail(db, doc, access), True


def check_version(row, expected):
    if row.version != expected:
        raise WebFailure(409, "stale_document")


async def append(db, uid, row, access, title, markdown, *, restored_from=None):
    row.version += 1
    row.title = title
    row.updated_at = datetime.now(timezone.utc)
    db.add(ProjectDocumentRevision(document_id=row.id, version=row.version, title=title, markdown=markdown,
                                   created_by=uid, restored_from=restored_from))
    await db.flush()
    return await detail(db, row, access)


async def save(db, uid, document_id, body):
    row, access = await read(db, uid, document_id, write=True)
    check_version(row, body.expected_version)
    current = await get_revision(db, row, row.version)
    if (body.title, body.markdown) == (current.title, current.markdown):
        return dto.Document(**summary(row, access).model_dump(), markdown=current.markdown)
    return await append(db, uid, row, access, body.title, body.markdown)


async def restore(db, uid, document_id, version, expected):
    row, access = await read(db, uid, document_id, write=True)
    check_version(row, expected)
    prior = await get_revision(db, row, version)
    if version == row.version:
        return await detail(db, row, access)
    return await append(db, uid, row, access, prior.title, prior.markdown, restored_from=version)


async def remove(db, uid, document_id, expected):
    row, _ = await read(db, uid, document_id, write=True, include_deleted=True)
    check_version(row, expected)
    if row.deleted_at is None:
        row.deleted_at = datetime.now(timezone.utc)
