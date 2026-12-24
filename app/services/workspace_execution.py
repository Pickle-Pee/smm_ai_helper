"""Server-owned Web context for Copilot and persisted graph provenance."""
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import partial
from uuid import UUID

from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy import select

from app.config import settings
from app.llm.provider_admission import provider_admission
from app.llm.spend_journal import QueuedIdentity, runtime_identity
from app.llm.staging_policy import live_staging_enabled, payload_digest
from app.llm.usage_observer import observe_usage
from app.services.web_usage import require_paid_dispatch, workspace_usage_hooks
from app.models import Membership, Organization, Project, ProjectBrand, WorkspaceMessage, WorkspaceThread
from app.services.organizations import ROLE_LEVEL, active_query

SCOPE_KEY = "workspace_scope"
SYNTHETIC_PROVENANCE = "staging_synthetic_v1"
_EXTERNAL_INPUTS = {"owned_site_url", "competitor_urls", "market_source_urls", "confirmation"}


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
    saved_scope = (message.generation_context or {}).get("scope")
    if isinstance(saved_scope, dict) and "delegation" in saved_scope:
        raise WorkspaceAccessChanged()
    scope = WorkspaceScope(owner_id=owner_id, org_id=thread.org_id, project_id=thread.project_id,
                           thread_id=thread.id, message_id=message.id, request_key=message.request_key,
                           revision=message.revision, membership_version=membership_version, brand_version=brand.version)
    return scope, message, brand


async def build_execution_context(db, owner_id, message_id):
    """Resolve the request author, project and brand from durable server rows."""
    scope, message, brand = await _scope_row(db, owner_id, message_id, lock=True)
    return WorkspaceExecutionContext(
        scope=scope,
        brand=brand_fields(brand),
        submitted=dict(message.input_json),
    )


def brand_fields(brand):
    return {**brand.extra_json, "product_description": brand.product_description,
            "audience": brand.audience, "tone": brand.tone, "goals": list(brand.goals)}


def synthetic_input_digest(scope, category, value, *, brand=None):
    """Approval for an operator-reviewed source, bound to the durable dialogue and versions."""
    root = scope.model_dump(mode="json", exclude={"message_id", "request_key"})
    data = {"category": category, "scope": root, "value": value}
    if brand is not None:
        data["brand"] = brand
    return payload_digest(data)


def synthetic_corpus_version():
    return payload_digest(sorted(settings.WEB_WORKSPACE_STAGING_INPUT_SHA256))


def approved_synthetic_submission(scope, submitted, brand):
    # Inline evidence is approved as part of the complete request. A network
    # location cannot establish the provenance of the bytes served from it.
    if any(submitted.get(key) for key in _EXTERNAL_INPUTS):
        return False
    return (synthetic_input_digest(scope, "submission", submitted, brand=brand)
            in settings.WEB_WORKSPACE_STAGING_INPUT_SHA256)


def synthetic_record(message, scope, saved):
    return {
        "corpus": synthetic_corpus_version(),
        "execution": payload_digest({"scope": scope, "input": message.input_json, "context": saved}),
    }


def has_synthetic_record(message, *, mentor=False):
    saved = message.generation_context or {}
    proof = saved.get(SYNTHETIC_PROVENANCE)
    if not proof:
        return False
    context = {key: value for key, value in saved.items() if key != SYNTHETIC_PROVENANCE}
    expected = synthetic_record(message, saved.get("scope"), context)
    if proof == expected:
        return True
    if not mentor:
        return False
    # A Mentor question can use an older saved strategy only if every approval
    # in its attested corpus remains active and the saved execution is intact.
    active = settings.WEB_WORKSPACE_STAGING_INPUT_SHA256
    return any(prior and prior < active and proof == {**expected, "corpus": payload_digest(sorted(prior))}
               for prior in settings.WEB_WORKSPACE_STAGING_PRIOR_MENTOR_CORPORA)


def parse_scope(value):
    from app.services.workspace_telegram_delegation import LinkedHistoryWorkspaceScope, TelegramWorkspaceScope

    if isinstance(value, TelegramWorkspaceScope) or (isinstance(value, dict) and "delegation" in value):
        return TelegramWorkspaceScope.model_validate(value)
    if isinstance(value, LinkedHistoryWorkspaceScope) or (isinstance(value, dict) and "telegram_history_grant" in value):
        return LinkedHistoryWorkspaceScope.model_validate(value)
    return WorkspaceScope.model_validate(value)


async def require_scope(db, owner_id, value, *, lock=True):
    from app.services.workspace_telegram_delegation import LinkedHistoryWorkspaceScope, TelegramWorkspaceScope
    from app.services.workspace_telegram_delegation import check_web_history_grant, verify_execution

    try:
        scope = parse_scope(value)
    except ValidationError:
        raise WorkspaceAccessChanged() from None
    if scope.owner_id != owner_id:
        raise WorkspaceAccessChanged()
    if isinstance(scope, TelegramWorkspaceScope):
        return await verify_execution(db, scope, lock=lock)
    current, message, brand = await _scope_row(db, owner_id, scope.message_id, lock=lock)
    saved_scope = (message.generation_context or {}).get("scope") or {}
    if isinstance(scope, LinkedHistoryWorkspaceScope):
        native = WorkspaceScope.model_validate(scope.model_dump(exclude={"telegram_history_grant"}))
        if current != native or saved_scope != scope.model_dump(mode="json"):
            raise WorkspaceAccessChanged()
        await check_web_history_grant(db, scope, scope.telegram_history_grant)
    elif current != scope or "telegram_history_grant" in saved_scope:
        raise WorkspaceAccessChanged()
    return message, brand


async def _workspace_identity(db, scope, message):
    from app.services.workspace_telegram_delegation import TelegramWorkspaceScope
    from app.web_shared_history_model import WorkspaceTelegramDelivery

    # A Telegram redelivery can create another Workspace UUID after SQL restore.
    # Fence by the original private-chat event across all Telegram routes.
    if isinstance(scope, TelegramWorkspaceScope):
        actor = scope.delegation.telegram_actor_id
        number = await db.scalar(select(WorkspaceTelegramDelivery.telegram_message_id).where(
            WorkspaceTelegramDelivery.message_id == message.id,
            WorkspaceTelegramDelivery.telegram_actor_id == actor))
        if not number:
            return None
        identity = ["telegram", actor, f"tg:{actor}:{actor}:{number}"]
    else:
        identity = ["workspace", scope.owner_id, scope.request_key, scope.revision]
    binding = [scope.model_dump(mode="json", exclude={"message_id"}), message.input_json]
    image = message.input_json.get("image")
    variants = image.get("variants", 1) if image is not None else 0
    return runtime_identity("workspace", identity, binding, images=variants)


def require_dialogue_mode(message):
    """Saved results stay readable across cutovers, paid continuations require matching provenance."""
    saved = message.generation_context or {}
    if settings.authenticated_dialogue_enabled() != ("authenticated_v1" in saved):
        raise WorkspaceAccessChanged()


async def _provider_check(sessions, owner_id, scope, *, synthetic, context=None, mentor=False, question=None, token=None):
    async with sessions() as db:
        message, brand = await require_scope(db, owner_id, scope, lock=False)
        scope = parse_scope(scope)
        if settings.WEB_USAGE_ENABLED:
            entitlement_user_id, _ = usage_authority(scope)
            await require_paid_dispatch(db, scope.org_id, entitlement_user_id)
        saved = message.generation_context or {}
        if not synthetic:
            require_dialogue_mode(message)
            if settings.authenticated_dialogue_enabled():
                if saved.get("scope") != scope.model_dump(mode="json") or saved.get("brand") != brand_fields(brand):
                    raise WorkspaceAccessChanged()
                if context is not None:
                    from app.services.workspace_dialogue import is_document_edit_request
                    if (context.submitted != message.input_json or context.brand != saved["brand"]
                            or context.conversation != saved.get("continuation", {}).get("context", {})
                            or payload_digest(context.dialogue) != saved["authenticated_v1"]
                            or (is_document_edit_request(context.submitted["message"])
                                and not settings.WEB_DOCUMENTS_ENABLED)):
                        raise WorkspaceAccessChanged()
            if mentor:
                return None  # The separate question claim owns this operation.
            identity = await _workspace_identity(db, scope, message)
            if saved.get("queue_v1"):
                from app.services.workspace_queue import validate_snapshot
                await validate_snapshot(db, message, scope, dispatch=True, token=token, graph=context is None)
                return QueuedIdentity(*identity)
            return identity
        if (saved.get("scope") != scope.model_dump(mode="json")
                or not has_synthetic_record(message, mentor=mentor)
                or saved.get("brand") != brand_fields(brand)
                or not approved_synthetic_submission(scope, message.input_json, saved["brand"])):
            raise WorkspaceAccessChanged()
        if context is not None and (
            context.submitted != message.input_json
            or context.brand != saved["brand"]
            or context.conversation != saved.get("continuation", {}).get("context", {})
            or context.dialogue != tuple(saved.get("dialogue", ()))
        ):
            raise WorkspaceAccessChanged()

        if mentor:
            if question is None:
                return None
            digest = synthetic_input_digest(scope, "mentor_question", question)
            if digest not in settings.WEB_WORKSPACE_STAGING_INPUT_SHA256:
                raise WorkspaceAccessChanged()
            return digest
        return synthetic_input_digest(scope, "submission", message.input_json, brand=saved["brand"])


def usage_authority(scope):
    from app.services.workspace_telegram_delegation import TelegramWorkspaceScope

    if isinstance(scope, TelegramWorkspaceScope):
        return scope.delegation.resource_owner_id, scope.delegation.origin_channel
    return scope.owner_id, "web"


@contextmanager
def workspace_provider(sessions, owner_id, scope, *, context=None, mentor=False, question=None, token=None):
    synthetic = live_staging_enabled()
    check = partial(_provider_check, sessions, owner_id, scope, synthetic=synthetic, context=context,
                    mentor=mentor, question=question, token=token)
    hooks = None
    if settings.WEB_USAGE_ENABLED:
        usage_scope = parse_scope(scope)
        entitlement_user_id, channel = usage_authority(usage_scope)
        hooks = workspace_usage_hooks(sessions, usage_scope, entitlement_user_id=entitlement_user_id,
                                      origin_channel=channel)
    with provider_admission(check, workspace=True, synthetic=synthetic), observe_usage(hooks):
        yield
