"""Admit an authorized Telegram delivery to the existing Workspace request stream."""

from datetime import datetime, timezone
from secrets import randbits
from time import time_ns
from uuid import UUID, uuid4

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError

from app.llm.staging_policy import live_staging_enabled
from app.models import ProjectBrand, User, WorkspaceMessage
from app.services import web_usage, workspace_requests, workspace_results
from app.services.web_shared_history import saved_reply
from app.services.workspace_dialogue import document_edit_parts, freeze_dialogue, select_dialogue
from app.services.workspace_execution import SYNTHETIC_PROVENANCE, WorkspaceAccessChanged, WorkspaceExecutionContext
from app.services.workspace_execution import approved_synthetic_submission, brand_fields, has_synthetic_record
from app.services.workspace_execution import require_scope, synthetic_record
from app.services.workspace_telegram_delegation import TelegramWorkspaceScope, execution_scope, resolve
from app.web_security import WebFailure
from app.web_shared_history_dto import TelegramMessageState
from app.web_shared_history_model import WorkspaceTelegramDelivery


def request_key() -> str:
    """Mint a normal Workspace UUIDv7. Native Telegram identities stay in the delivery table."""
    entropy = randbits(74)
    value = ((time_ns() // 1_000_000) << 80) | (7 << 76) | ((entropy >> 62) << 64)
    value |= (2 << 62) | (entropy & ((1 << 62) - 1))
    return f"w-{UUID(int=value)}"


async def lock_authorities(db, permission):
    query = select(User.id).where(User.id.in_((permission.author_id, permission.resource_owner_id))).order_by(User.id)
    try:
        await db.execute(query.with_for_update(nowait=True))
        await resolve(db, permission.telegram_actor_id, permission.thread_id, expected=permission)
    except WorkspaceAccessChanged:
        raise WebFailure(404, "not_found") from None
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) == "55P03":
            raise WebFailure(409, "request_conflict") from None
        raise


def restored_context(message):
    saved = message.generation_context or {}
    scope = TelegramWorkspaceScope.model_validate(saved["scope"])
    return WorkspaceExecutionContext(scope, saved["brand"], message.input_json, dialogue=tuple(saved.get("dialogue", ())))


async def prepare(db, permission, telegram_message_id: int, text: str, reader):
    """Allocate the next sequence under the same thread lock as browser submissions."""
    thread, _, _ = await workspace_requests.lock_thread(db, permission.resource_owner_id, permission.thread_id, "editor")
    await lock_authorities(db, permission)
    delivery = await db.get(WorkspaceTelegramDelivery, (permission.telegram_actor_id, telegram_message_id))
    if delivery is not None:
        message = await db.get(WorkspaceMessage, delivery.message_id)
        context = restored_context(message)
        if context.scope.delegation != permission or message.input_json != {"message": text}:
            raise WebFailure(409, "request_conflict")
        state = await workspace_results.inspect(db, message, permission.author_id)
        payload = workspace_requests.copilot_payload(message.request_key, message.input_json)
        retry = state.state == "pending" and (not live_staging_enabled() or has_synthetic_record(message))
        if not retry:
            return message.id, None, payload
        if document_edit_parts(text):
            raise WebFailure(403, "feature_disabled")
        return message.id, await workspace_requests.resume_context(db, message), payload

    if document_edit_parts(text):
        raise WebFailure(403, "feature_disabled")
    previous = await workspace_requests.latest_message(db, thread.id)
    if previous is not None:
        outcome = await workspace_results.inspect(db, previous, permission.author_id)
        if outcome.state in workspace_results.ACTIVE:
            raise WebFailure(409, "thread_busy")
        if outcome.snapshot is None:
            await workspace_results.inspect(db, previous, permission.author_id, reader, project=True)

    try:
        await web_usage.admit_workspace_request(db, permission.org_id, permission.author_id, image=False,
                                               entitlement_user_id=permission.resource_owner_id)
    except web_usage.UsageDenied as exc:
        raise WebFailure(exc.status, exc.code, quota=exc.quota) from None
    brand = await db.scalar(select(ProjectBrand).where(ProjectBrand.project_id == permission.project_id)
                            .with_for_update(read=True))
    if brand is None or brand.version != permission.brand_version:
        raise WebFailure(409, "stale_project")
    fields = brand_fields(brand)
    if not any(fields.get(name) for name in ("product_description", "product")):
        raise WebFailure(403, "feature_disabled")

    key = request_key()
    submitted = {"message": text}
    payload = workspace_requests.copilot_payload(key, submitted)
    message = WorkspaceMessage(id=uuid4(), thread_id=thread.id, author_id=permission.author_id,
                               seq=await workspace_results.last_seq(db, thread.id) + 1,
                               request_key=key, revision=1, input_json=submitted)
    scope = execution_scope(permission, message)
    synthetic = live_staging_enabled()
    if synthetic and not approved_synthetic_submission(scope, message.input_json, fields):
        raise WebFailure(403, "feature_disabled")
    dialogue = await select_dialogue(db, scope, telegram_grant=permission)
    saved_scope = scope.model_dump(mode="json")
    context = {"scope": saved_scope, "brand": fields, **freeze_dialogue(dialogue)}
    if synthetic:
        context[SYNTHETIC_PROVENANCE] = synthetic_record(message, saved_scope, context)
    message.generation_context = context
    db.add(message)
    await db.flush()
    db.add(WorkspaceTelegramDelivery(telegram_actor_id=permission.telegram_actor_id,
                                    telegram_message_id=telegram_message_id, message_id=message.id))
    if thread.title is None:
        thread.title = " ".join(text.split())[:200]
    thread.updated_at = datetime.now(timezone.utc)
    return message.id, workspace_requests.context_of(message, dialogue=dialogue), payload


async def delivery_result(db, actor, thread_id, message_id, reader):
    """Fence private Telegram result delivery and materialize an existing receipt only."""
    message = await db.get(WorkspaceMessage, message_id)
    if message is None or message.thread_id != thread_id:
        raise WebFailure(404, "not_found")
    try:
        context = restored_context(message)
    except (ValidationError, KeyError):
        raise WebFailure(404, "not_found") from None
    scope = context.scope
    if scope.delegation.telegram_actor_id != actor:
        raise WebFailure(404, "not_found")
    await workspace_requests.lock_thread(db, scope.delegation.resource_owner_id, thread_id)
    await require_scope(db, scope.owner_id, scope)
    outcome = await workspace_results.inspect(db, message, scope.owner_id, reader, project=True)
    return TelegramMessageState(message_id=message.id, state=outcome.state,
                                text=saved_reply(outcome.snapshot) if outcome.snapshot is not None else None)
