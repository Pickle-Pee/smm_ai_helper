"""Erase eligible personal Web accounts and carry the erasure over a restore."""

import hashlib
import hmac
import json
import os
import re
import socket
import stat
from datetime import datetime, timedelta
from pathlib import Path

import anyio
from sqlalchemy import delete, exists, or_, select, text, update
from sqlalchemy.exc import IntegrityError

from app.config import settings
from app.models import (
    AccountLink, ActiveAccountLink, BrandProfile, EmailAuthProof, ExternalIdentity, Job, JobStatus,
    MarketingRun, Membership, Organization, Project, ProjectDocument, ProjectDocumentRevision, Task,
    User, WebSession, WorkspaceMessage, WorkspaceResultSnapshot, WorkspaceThread,
)
from app.services import web_auth
from app.services.image_storage import opaque_owner_directory, purge_owner_images
from app.workflows.workspace_image import storage_scope


class ErasureNeedsReview(ValueError):
    """The account requires a policy decision or has active work."""


class ErasureJournalUnavailable(OSError):
    """The durable erasure journal is missing or cannot be verified."""


class RecentAuthenticationRequired(ValueError):
    """The browser must authenticate again before erasure."""


_JOURNAL_MAX_BYTES = 16 * 1024 * 1024
_JOURNAL_RECORD_MAX_BYTES = 16 * 1024
_MAX_PROJECTS = 128



def _mirror_record(record: bytes) -> None:
    path = settings.WEB_PRIVACY_ERASURE_MIRROR_SOCKET
    if not path and settings.DEPLOYMENT_ENV != "production":
        return
    if not Path(path).is_absolute():
        raise ErasureJournalUnavailable("Erasure journal mirror is unconfigured")
    expected = hashlib.sha256(record).hexdigest().encode("ascii") + b"\n"
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(35)
            conn.connect(path)
            conn.sendall(record)
            conn.shutdown(socket.SHUT_WR)
            with conn.makefile("rb") as stream:
                acknowledged = stream.read(len(expected) + 1)
    except OSError:
        raise ErasureJournalUnavailable("Erasure journal mirror is unavailable") from None
    if not hmac.compare_digest(expected, acknowledged):
        raise ErasureJournalUnavailable("Erasure journal mirror did not confirm the record")

def _journal(event=None, media_dirs=()):
    # Recovery and the application share this owner-only volume outside DB backups.
    # The release runtime is Linux, so no-follow and flock are available.
    import fcntl

    path = Path(settings.WEB_PRIVACY_ERASURE_JOURNAL)
    key = settings.WEB_PRIVACY_ERASURE_JOURNAL_KEY.get_secret_value().encode()
    if not path.is_absolute() or len(key) < 32 or key == settings.WEB_CSRF_SECRET.get_secret_value().encode():
        raise ErasureJournalUnavailable("Erasure journal is unconfigured")
    descriptor = os.open(path, os.O_RDWR | os.O_APPEND | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "r+b") as journal:
        try:
            fcntl.flock(journal, (fcntl.LOCK_EX | fcntl.LOCK_NB) if event else fcntl.LOCK_SH)
        except BlockingIOError:
            raise ErasureJournalUnavailable("Erasure journal is busy") from None
        metadata = os.fstat(descriptor)
        if (not stat.S_ISREG(metadata.st_mode) or metadata.st_mode & 0o077
                or metadata.st_uid != os.geteuid() or metadata.st_nlink != 1
                or metadata.st_size > _JOURNAL_MAX_BYTES - _JOURNAL_RECORD_MAX_BYTES):
            raise ErasureJournalUnavailable("Erasure journal is unsafe or full")
        previous = {}
        for line in journal:
            if len(line) > _JOURNAL_RECORD_MAX_BYTES or not line.endswith(b"\n"):
                raise ErasureJournalUnavailable("Invalid erasure journal record")
            try:
                marker, signature = line.rstrip(b"\n").rsplit(b" ", 1)
                expected = hmac.new(key, marker, hashlib.sha256).hexdigest().encode("ascii")
                if not hmac.compare_digest(expected, signature):
                    raise ValueError()
                owner, created, folders = json.loads(marker)
                if (type(owner) is not int or owner <= 0 or not isinstance(folders, list)
                        or len(folders) > _MAX_PROJECTS
                        or any(not re.fullmatch(r"[a-f0-9]{64}", folder) for folder in folders)):
                    raise ValueError()
                previous.setdefault((owner, datetime.fromisoformat(created)), set()).update(folders)
            except (TypeError, ValueError):
                raise ErasureJournalUnavailable("Invalid erasure journal record") from None
        if event is not None:
            folders = set(media_dirs) | previous.get(event, set())
            marker = json.dumps([event[0], event[1].isoformat(), sorted(folders)],
                                separators=(",", ":")).encode("ascii")
            signature = hmac.new(key, marker, hashlib.sha256).hexdigest().encode("ascii")
            record = marker + b" " + signature + b"\n"
            if len(folders) > _MAX_PROJECTS or len(record) > _JOURNAL_RECORD_MAX_BYTES:
                raise ErasureJournalUnavailable("Erasure journal record is too large")
            # Confirm independent durability before the database commits. Retrying
            # an already journaled event confirms coverage of the same identity and media.
            _mirror_record(record)
            if event not in previous or folders != previous[event]:
                journal.write(record)
                journal.flush()
                os.fsync(descriptor)
        return previous


async def _purge_personal_account(db, user):
    uid = user.id
    own_org = select(Organization.id).where(Organization.personal_user_id == uid, Organization.kind == "personal")
    collaborative = (
        select(Membership.org_id).where(or_(
            (Membership.user_id == uid) & ~Membership.org_id.in_(own_org),
            Membership.org_id.in_(own_org) & (Membership.user_id != uid),
        )),
        select(Project.id).where(Project.org_id.in_(own_org), Project.created_by != uid),
        select(WorkspaceThread.id).where(WorkspaceThread.org_id.in_(own_org), WorkspaceThread.created_by != uid),
        select(WorkspaceMessage.id).join(WorkspaceThread).where(
            WorkspaceThread.org_id.in_(own_org), WorkspaceMessage.author_id != uid,
        ),
        select(ProjectDocument.id).where(ProjectDocument.org_id.in_(own_org), ProjectDocument.created_by != uid),
        select(ProjectDocumentRevision.document_id).join(ProjectDocument).where(
            ProjectDocument.org_id.in_(own_org), ProjectDocumentRevision.created_by != uid,
        ),
        select(Job.job_id).where(Job.user_id == uid, Job.status.in_((JobStatus.PENDING, JobStatus.RUNNING))),
        select(Task.id).where(Task.user_id == uid, Task.status == "running"),
        select(WorkspaceMessage.id).where(
            WorkspaceMessage.author_id == uid, WorkspaceMessage.core_claimed.is_(True),
            ~select(WorkspaceResultSnapshot.id).where(
                WorkspaceResultSnapshot.request_id == WorkspaceMessage.id,
            ).exists(),
        ),
        select(MarketingRun.run_id).where(MarketingRun.user_id == uid,
                                         MarketingRun.status.in_(("created", "queued", "running"))),
    )
    if user.telegram_id is not None:
        raise ErasureNeedsReview()
    for query in collaborative:
        if await db.scalar(select(exists(query))):
            raise ErasureNeedsReview()

    projects = (await db.execute(select(Project.org_id, Project.id).where(Project.org_id.in_(own_org))
                                 .limit(_MAX_PROJECTS + 1))).all()
    if len(projects) > _MAX_PROJECTS:
        raise ErasureNeedsReview()
    media_dirs = {opaque_owner_directory(storage_scope({"org_id": org_id, "project_id": project_id, "owner_id": uid}))
                  for org_id, project_id in projects}

    links = select(AccountLink.id).where(or_(AccountLink.email_user_id == uid, AccountLink.telegram_user_id == uid))
    peers = select(ActiveAccountLink.user_id).where(ActiveAccountLink.link_id.in_(links), ActiveAccountLink.user_id != uid)
    await db.execute(update(WebSession).where(WebSession.user_id.in_(peers), WebSession.revoked_at.is_(None))
                     .values(revoked_at=await web_auth._now(db)))
    await db.execute(delete(ActiveAccountLink).where(ActiveAccountLink.link_id.in_(links)))
    await db.execute(delete(AccountLink).where(AccountLink.id.in_(links)))
    email = select(ExternalIdentity.subject).where(
        ExternalIdentity.user_id == uid, ExternalIdentity.provider == "email",
    )
    await db.execute(delete(EmailAuthProof).where(EmailAuthProof.email.in_(email)))
    for model in (Task, BrandProfile, MarketingRun):
        await db.execute(delete(model).where(model.user_id == uid))
    # After pg_restore the immediate (org_id, default_for_user) check can
    # run before the organization's ON DELETE CASCADE reaches this project.
    await db.execute(delete(Project).where(
        Project.org_id.in_(own_org), Project.default_for_user == uid, Project.created_by == uid,
    ))
    await db.execute(delete(User).where(User.id == uid))
    await db.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    return media_dirs


async def erase_account(db, user_id, session_id):
    user = await db.get(User, user_id, with_for_update=True)
    if user is None:
        raise ErasureNeedsReview()
    account_identity = (user.id, user.created_at)
    session = await db.get(WebSession, session_id, populate_existing=True)
    now = await web_auth._now(db)
    if (session is None or session.user_id != user_id or session.created_at + timedelta(minutes=10) <= now
            or not await web_auth._active_session(db, session, now)):
        raise RecentAuthenticationRequired()
    try:
        media_dirs = await _purge_personal_account(db, user)
    except IntegrityError:
        raise ErasureNeedsReview() from None
    # Write only an authorized, constraint-checked erasure before the DB commit.
    # A committed erase always has a durable record outside the backed-up database.
    previous = await anyio.to_thread.run_sync(_journal, account_identity, media_dirs)
    return media_dirs | previous.get(account_identity, set())


async def reconcile_restored_accounts(db):
    if not settings.WEB_PRIVACY_ERASURE_JOURNAL and settings.DEPLOYMENT_ENV != "production":
        return 0
    records = await anyio.to_thread.run_sync(_journal)
    erased = 0
    for (user_id, created_at), folders in sorted(records.items()):
        user = await db.get(User, user_id, with_for_update=True)
        if user is not None and user.created_at == created_at:
            folders |= await _purge_personal_account(db, user)
            erased += 1
        await anyio.to_thread.run_sync(purge_owner_images, folders)
    return erased
