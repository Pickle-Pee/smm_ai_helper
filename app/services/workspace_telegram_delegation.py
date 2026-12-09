"""Explicit write authority for one shared personal Workspace thread."""

from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, TypeAdapter, ValidationError
from sqlalchemy import String, cast, select

from app.config import settings
from app.models import Membership, Organization, Project, ProjectBrand, User, WorkspaceMessage, WorkspaceThread
from app.services import organizations, telegram_brand_selection, web_shared_history
from app.services.identity_service import IdentityService
from app.services.workspace_execution import WorkspaceAccessChanged, WorkspaceScope
from app.web_security import WebFailure
from app.web_shared_history_dto import TelegramShareState
from app.web_shared_history_model import WorkspaceTelegramOrigin, WorkspaceTelegramShare


class TelegramDelegation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    resource_owner_id: int
    author_id: int
    telegram_actor_id: int
    origin_channel: Literal["telegram"] = "telegram"
    grant_version: UUID
    thread_id: UUID
    project_id: UUID
    org_id: UUID
    membership_version: int
    brand_version: int


class TelegramOriginGrant(TelegramDelegation):
    origin_binding_id: UUID


Grant = TelegramOriginGrant | TelegramDelegation
_GRANT_CODEC = TypeAdapter(Grant)


def enabled() -> bool:
    return settings.workspace_telegram_continuation_enabled()


async def get_write_grant(db, principal, thread_id) -> TelegramShareState:
    await web_shared_history.owned_thread(db, principal, thread_id)
    scope = await web_shared_history.web_scope(db, principal)
    share = await db.get(WorkspaceTelegramShare, thread_id)
    return TelegramShareState(active=(scope is not None and share is not None and share.owner_id == scope.owner_id
                                      and share.proof_key == scope.proof_key and share.write_grant_version is not None))


async def set_write_grant(db, principal, thread_id, active: bool) -> TelegramShareState:
    if not enabled():
        raise WebFailure(403, "feature_disabled")
    await web_shared_history.owned_thread(db, principal, thread_id, write=True)
    scope = await web_shared_history.web_scope(db, principal) if active else None
    share = await db.get(WorkspaceTelegramShare, thread_id, with_for_update=True, populate_existing=True)
    if active:
        if scope is None or share is None or share.owner_id != scope.owner_id or share.proof_key != scope.proof_key:
            raise WebFailure(409, "telegram_identity_required")
        if share.write_grant_version is None:
            share.write_grant_version = uuid4()
    elif share is not None:
        share.write_grant_version = None
    return TelegramShareState(active=active)


async def resolve(db, telegram_actor: int, thread_id: UUID, *, expected: TelegramDelegation | None = None):
    """Fence delegation with the current account proof, opt-in and project versions."""
    if not enabled():
        raise WorkspaceAccessChanged()
    scope = await telegram_brand_selection.access(db, telegram_actor)
    author_id = await IdentityService.resolve_telegram_user_id(db, telegram_actor)
    if scope is None or author_id is None:
        raise WorkspaceAccessChanged()
    owner = scope.owner_id
    query = (organizations.active_query(owner)
             .join(Project, Project.org_id == Organization.id)
             .join(ProjectBrand, ProjectBrand.project_id == Project.id)
             .join(WorkspaceThread, WorkspaceThread.project_id == Project.id)
             .join(WorkspaceTelegramShare, WorkspaceTelegramShare.thread_id == WorkspaceThread.id)
             .where(Organization.kind == "personal", Organization.personal_user_id == owner,
                    Membership.role == "owner", Project.status == "active", WorkspaceThread.id == thread_id,
                    WorkspaceThread.created_by == owner, WorkspaceThread.deleted_at.is_(None),
                    WorkspaceTelegramShare.owner_id == owner, WorkspaceTelegramShare.proof_key == scope.proof_key,
                    WorkspaceTelegramShare.write_grant_version.is_not(None))
             .with_only_columns(Organization.id.label("org_id"), Project.id.label("project_id"),
                                Membership.version.label("membership_version"), ProjectBrand.version.label("brand_version"),
                                WorkspaceTelegramShare.write_grant_version)
             .with_for_update(read=True, of=WorkspaceTelegramShare))
    row = (await db.execute(query)).one_or_none()
    if row is None:
        raise WorkspaceAccessChanged()
    current = TelegramDelegation(resource_owner_id=owner, author_id=author_id, telegram_actor_id=telegram_actor,
                                 grant_version=row.write_grant_version, thread_id=thread_id, project_id=row.project_id,
                                 org_id=row.org_id, membership_version=row.membership_version, brand_version=row.brand_version)
    from app.services.workspace_telegram_origins import bind_current

    source = await bind_current(db, current)
    if source is not None:
        current = TelegramOriginGrant(**current.model_dump(), origin_binding_id=source.id)
    if expected is not None and current != expected:
        raise WorkspaceAccessChanged()
    return current


class TelegramWorkspaceScope(WorkspaceScope):
    """The existing Workspace scope identifies the author, with a separate delivery grant."""

    delegation: Grant


def execution_scope(grant: TelegramDelegation, message) -> TelegramWorkspaceScope:
    return TelegramWorkspaceScope(owner_id=grant.author_id, org_id=grant.org_id, project_id=grant.project_id,
                                  thread_id=grant.thread_id, message_id=message.id, request_key=message.request_key,
                                  revision=message.revision, membership_version=grant.membership_version,
                                  brand_version=grant.brand_version, delegation=grant)


async def verify_execution(db, scope: TelegramWorkspaceScope, *, lock: bool):
    grant = scope.delegation
    if lock:
        try:
            await web_shared_history.lock_personal_project(db, grant.resource_owner_id, grant.project_id)
        except WebFailure as exc:
            if exc.status != 404:
                raise
            raise WorkspaceAccessChanged() from None
    query = (select(WorkspaceMessage, ProjectBrand)
             .join(WorkspaceThread, WorkspaceThread.id == WorkspaceMessage.thread_id)
             .join(ProjectBrand, ProjectBrand.project_id == WorkspaceThread.project_id)
             .where(WorkspaceMessage.id == scope.message_id, WorkspaceMessage.author_id == grant.author_id,
                    WorkspaceThread.id == grant.thread_id, WorkspaceThread.org_id == grant.org_id,
                    WorkspaceThread.project_id == grant.project_id, WorkspaceThread.deleted_at.is_(None)))
    if lock:
        query = query.with_for_update(read=True, of=(WorkspaceThread, ProjectBrand))
    result = (await db.execute(query)).one_or_none()
    if result is None:
        raise WorkspaceAccessChanged()
    message, brand = result
    current = await resolve(db, grant.telegram_actor_id, grant.thread_id, expected=grant)
    saved_scope = (message.generation_context or {}).get("scope")
    if execution_scope(current, message) != scope or saved_scope != scope.model_dump(mode="json"):
        raise WorkspaceAccessChanged()
    return message, brand


class LinkedHistoryWorkspaceScope(WorkspaceScope):
    """A Web-authored turn whose frozen prompt includes explicitly delegated Telegram history."""

    telegram_history_grant: Grant


async def web_history_grant(db, native_scope: WorkspaceScope):
    if not enabled():
        return None
    recorded = WorkspaceMessage.generation_context["scope"]["delegation"]
    query = (select(recorded)
             .join(WorkspaceTelegramShare, WorkspaceTelegramShare.thread_id == WorkspaceMessage.thread_id)
             .where(WorkspaceMessage.thread_id == native_scope.thread_id,
                    WorkspaceTelegramShare.owner_id == native_scope.owner_id,
                    recorded["grant_version"].astext == cast(WorkspaceTelegramShare.write_grant_version, String))
             .order_by(WorkspaceMessage.seq.desc()).limit(1))
    value = await db.scalar(query)
    try:
        if value is not None:
            grant = _GRANT_CODEC.validate_python(value)
        else:
            actor = await db.scalar(select(User.telegram_id).join(
                WorkspaceTelegramOrigin, WorkspaceTelegramOrigin.source_author_id == User.id,
            ).where(WorkspaceTelegramOrigin.thread_id == native_scope.thread_id))
            if actor is None:
                return None
            grant = await resolve(db, actor, native_scope.thread_id)
            if not isinstance(grant, TelegramOriginGrant):
                return None
        await check_web_history_grant(db, native_scope, grant)
    except (ValidationError, WorkspaceAccessChanged):
        return None
    return grant


async def check_web_history_grant(db, scope: WorkspaceScope, grant: TelegramDelegation):
    if (scope.owner_id != grant.resource_owner_id or scope.thread_id != grant.thread_id
            or scope.project_id != grant.project_id or scope.org_id != grant.org_id
            or scope.brand_version != grant.brand_version or scope.membership_version != grant.membership_version):
        raise WorkspaceAccessChanged()
    await resolve(db, grant.telegram_actor_id, grant.thread_id, expected=grant)
