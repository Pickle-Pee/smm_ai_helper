"""Server-owned Web context for Copilot and persisted graph provenance."""
from dataclasses import dataclass, field
from functools import partial
from uuid import UUID

from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy import select

from app.llm.provider_admission import provider_admission
from app.models import Membership, Organization, Project, ProjectBrand, WorkspaceMessage, WorkspaceThread
from app.services.organizations import ROLE_LEVEL, active_query

SCOPE_KEY = "workspace_scope"


class WorkspaceAccessChanged(ValueError):
    """The persisted request can no longer use its original project and brand."""


class WorkspaceScope(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    owner_id: int
    org_id: UUID
    project_id: UUID
    thread_id: UUID
    message_id: UUID
    request_key: str
    revision: int
    membership_version: int
    brand_version: int


@dataclass(frozen=True)
class WorkspaceExecutionContext:
    scope: WorkspaceScope
    brand: dict
    submitted: dict
    conversation: dict = field(default_factory=dict)
    dialogue: tuple[dict, ...] = ()


async def _scope_row(db, owner_id, message_id, *, lock):
    query = (active_query(owner_id)
             .join(Project, Project.org_id == Organization.id)
             .join(ProjectBrand, ProjectBrand.project_id == Project.id)
             .join(WorkspaceThread, WorkspaceThread.project_id == Project.id)
             .join(WorkspaceMessage, WorkspaceMessage.thread_id == WorkspaceThread.id)
             .where(WorkspaceMessage.id == message_id, WorkspaceMessage.author_id == owner_id,
                    WorkspaceThread.deleted_at.is_(None), Project.status != "archived")
             .with_only_columns(WorkspaceMessage, WorkspaceThread, ProjectBrand, Membership.role, Membership.version))
    if lock:
        query = query.with_for_update(read=True, of=(Membership, Organization, Project, ProjectBrand,
                                                     WorkspaceThread))
    row = (await db.execute(query)).one_or_none()
    if row is None or ROLE_LEVEL[row.role] < ROLE_LEVEL["editor"]:
        raise WorkspaceAccessChanged()
    message, thread, brand, _, membership_version = row
    scope = WorkspaceScope(owner_id=owner_id, org_id=thread.org_id, project_id=thread.project_id,
                           thread_id=thread.id, message_id=message.id, request_key=message.request_key,
                           revision=message.revision, membership_version=membership_version, brand_version=brand.version)
    return scope, message, brand


async def build_execution_context(db, owner_id, message_id):
    """Resolve the request author, project and brand from durable server rows."""
    scope, message, brand = await _scope_row(db, owner_id, message_id, lock=True)
    return WorkspaceExecutionContext(
        scope=scope,
        brand={**brand.extra_json, "product_description": brand.product_description,
               "audience": brand.audience, "tone": brand.tone, "goals": list(brand.goals)},
        submitted=dict(message.input_json),
    )


async def require_scope(db, owner_id, value, *, lock=True):
    try:
        scope = WorkspaceScope.model_validate(value)
    except ValidationError:
        raise WorkspaceAccessChanged() from None
    if scope.owner_id != owner_id:
        raise WorkspaceAccessChanged()
    current, _, _ = await _scope_row(db, owner_id, scope.message_id, lock=lock)
    if current != scope:
        raise WorkspaceAccessChanged()


async def _provider_check(sessions, owner_id, scope):
    async with sessions() as db:
        await require_scope(db, owner_id, scope, lock=False)


def workspace_provider(sessions, owner_id, scope):
    return provider_admission(partial(_provider_check, sessions, owner_id, scope), workspace=True)
