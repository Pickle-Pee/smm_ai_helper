"""Authorize, admit and recover Web requests on the existing Copilot runtime."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy import exists, literal, select, union_all

from app import web_workspace_dto as dto
from app.config import settings
from app.llm import spend_journal
from app.llm.provider_admission import ProviderDispatchPaused
from app.marketing_copilot.api_contracts import BusinessContext, ExecuteRequest
from app.marketing_copilot.api_errors import CopilotAPIError
from app.models import Job, User, WorkspaceMessage, WorkspaceResultSnapshot, WorkspaceThread
from app.services import web_usage
from app.services import web_workspace as threads
from app.services import workspace_images as images
from app.services import workspace_results as results
from app.llm.staging_policy import live_staging_enabled
from app.services.workspace_dialogue import (
    document_edit_parts, freeze_dialogue, restore_dialogue, select_dialogue, workspace_dialogue_enabled,
)
from app.services.workspace_telegram_delegation import LinkedHistoryWorkspaceScope, web_history_grant
from app.services.workspace_execution import (
    SYNTHETIC_PROVENANCE, WorkspaceAccessChanged, WorkspaceExecutionContext, parse_scope,
    approved_synthetic_submission, build_execution_context, has_synthetic_record, require_scope, synthetic_record, usage_authority,
)
from app.web_security import WebFailure
from app.web_shared_history_model import WorkspaceTelegramOrigin
from app.workflows.schemas import StartImageRequest


async def lock_thread(db, uid, thread_id, minimum="viewer", *, include_removed=False):
    row = await threads.thread_row(db, uid, thread_id, include_removed=include_removed)
    if db.info.get("recovery_read"):
        access = await threads.project_access(db, uid, row[0].project_id, minimum)
        return row[0], row[1], access
    access = await threads.project_access(db, uid, row[0].project_id, minimum, lock=True)
    thread = await db.scalar(select(WorkspaceThread).where(WorkspaceThread.id == thread_id)
                             .with_for_update().execution_options(populate_existing=True))
    if thread is None or (thread.deleted_at is not None and not include_removed):
        raise WebFailure(404, "not_found")
    return thread, row[1], access


async def latest_message(db, thread_id):
    return await db.scalar(select(WorkspaceMessage).where(WorkspaceMessage.thread_id == thread_id)
                           .order_by(WorkspaceMessage.seq.desc()).limit(1))


async def previous_context(db, scope):
    """Reuse the latest accepted business input of this author under this project's current scope."""
    previous = await db.scalar(select(WorkspaceMessage).join(
        WorkspaceResultSnapshot, WorkspaceResultSnapshot.request_id == WorkspaceMessage.id,
    ).where(
        WorkspaceMessage.thread_id == scope.thread_id, WorkspaceMessage.author_id == scope.owner_id,
        WorkspaceMessage.generation_context["scope"]["delegation"].astext.is_(None),
        WorkspaceMessage.generation_context["scope"]["telegram_history_grant"].astext.is_(None),
        WorkspaceMessage.request_key != scope.request_key,
        WorkspaceResultSnapshot.kind.in_(("DIRECT_RESULT", "MODULE_RESULT", "RUN")),
        WorkspaceResultSnapshot.state.in_(("completed", "completed_with_limitations")),
    ).order_by(WorkspaceMessage.seq.desc()).limit(1))
    if previous is None or previous.generation_context is None:
        return None
    if settings.authenticated_dialogue_enabled() != ("authenticated_v1" in previous.generation_context):
        return None
    if live_staging_enabled() and not has_synthetic_record(previous):
        return None
    original = previous.generation_context["scope"]
    current = scope.model_dump(mode="json")
    if any(original.get(key) != current[key]
           for key in ("owner_id", "org_id", "project_id", "thread_id", "brand_version", "membership_version")):
        return None
    inherited = previous.generation_context.get("continuation", {}).get("context", {})
    fields = BusinessContext.model_validate({**inherited, **previous.input_json.get("context", {})}).model_dump(exclude_unset=True)
    if not fields:
        return None
    return {"message_id": str(previous.id), "context": fields}


def copilot_payload(request_key, submitted):
    return ExecuteRequest.model_validate({**submitted, "request_key": request_key})


def check_document_edit(submitted):
    parts = document_edit_parts(submitted["message"])
    if parts is None:
        return False
    if not workspace_dialogue_enabled() or (
        settings.authenticated_dialogue_enabled() and not settings.WEB_DOCUMENTS_ENABLED
    ):
        raise WebFailure(403, "feature_disabled")
    if set(submitted) != {"message"} or not parts[1].strip():
        raise WebFailure(422, "invalid_request")
    return True


async def resume_context(db, message):
    context = context_of(message)
    try:
        if settings.authenticated_dialogue_enabled():
            await require_scope(db, message.author_id, context.scope)
        entitlement_owner, _ = usage_authority(context.scope)
        await web_usage.require_paid_dispatch(db, context.scope.org_id, entitlement_owner)
        dialogue = await restore_dialogue(db, context.scope, message.generation_context)
    except web_usage.UsageDenied as exc:
        raise WebFailure(exc.status, exc.code, quota=exc.quota) from None
    except WorkspaceAccessChanged:
        raise WebFailure(409, "request_conflict") from None
    return context_of(message, dialogue=dialogue)


async def prepared(db, uid, thread_id, body, reader):
    submitted = body.model_dump(mode="json", exclude={"request_key", "revision"}, exclude_unset=True)
    try:
        if body.image is not None:
            if not settings.WEB_WORKSPACE_IMAGES_ENABLED:
                raise WebFailure(403, "feature_disabled")
            if body.revision != 1 or set(submitted) - {"message", "image"}:
                raise WebFailure(422, "invalid_request")
            payload = StartImageRequest(request_key=body.request_key, message=body.message, **body.image.model_dump())
        else:
            payload = copilot_payload(body.request_key, submitted)
    except ValidationError:
        raise WebFailure(422, "invalid_request") from None
    thread, _, access = await lock_thread(db, uid, thread_id, "editor")
    if access.status == "archived":
        raise WebFailure(403, "feature_disabled")
    # Serialize one author's key even when concurrent submissions target different threads.
    await db.execute(select(User.id).where(User.id == uid).with_for_update())
    previous = await db.scalar(select(WorkspaceMessage).where(
        WorkspaceMessage.author_id == uid, WorkspaceMessage.request_key == body.request_key
    ).order_by(WorkspaceMessage.revision.desc()).limit(1))
    if previous is not None and (previous.thread_id != thread_id
                                 or "delegation" in ((previous.generation_context or {}).get("scope") or {})):
        raise WebFailure(409, "request_conflict")

    if previous is not None and previous.revision >= body.revision:
        existing = await db.scalar(select(WorkspaceMessage).where(
            WorkspaceMessage.author_id == uid, WorkspaceMessage.request_key == body.request_key,
            WorkspaceMessage.revision == body.revision, WorkspaceMessage.thread_id == thread_id))
        if existing is None or existing.input_json != submitted:
            raise WebFailure(409, "request_conflict")
        state = await results.inspect(db, existing, uid)
        if state.state != "pending":
            return existing.id, None, payload
        check_document_edit(submitted)
        return existing.id, await resume_context(db, existing), payload
    editing = check_document_edit(submitted)
    if previous is None and body.revision != 1:
        raise WebFailure(409, "revision_conflict")
    if previous is not None:
        state = await results.inspect(db, previous, uid)
        if (body.revision != previous.revision + 1 or state.state != "needs_input"
                or previous.input_json.get("message") != body.message or previous.generation_context is None):
            raise WebFailure(409, "revision_conflict")
        await results.inspect(db, previous, uid, project=True)
    head = await latest_message(db, thread_id)
    if head is not None:
        state = await results.inspect(db, head, uid)
        if state.state in results.ACTIVE:
            raise WebFailure(409, "thread_busy")
        if state.snapshot is None:
            await results.inspect(db, head, uid, reader, project=True)
    try:
        await web_usage.admit_workspace_request(db, thread.org_id, uid, image=body.image is not None)
    except web_usage.UsageDenied as exc:
        raise WebFailure(exc.status, exc.code, quota=exc.quota) from None
    message = WorkspaceMessage(id=uuid4(), thread_id=thread.id, author_id=uid,
                               seq=await results.last_seq(db, thread_id) + 1, request_key=body.request_key,
                               revision=body.revision, input_json=submitted)
    db.add(message)
    await db.flush()
    try:
        context = await build_execution_context(db, uid, message.id)
    except WorkspaceAccessChanged:
        raise WebFailure(403, "feature_disabled") from None
    if not any(context.brand.get(name) for name in ("product_description", "product")):
        raise WebFailure(403, "feature_disabled")
    synthetic = live_staging_enabled()
    if previous is not None:
        frozen = await resume_context(db, previous)
        if (context.scope.brand_version != frozen.scope.brand_version
                or context.scope.membership_version != frozen.scope.membership_version):
            raise WebFailure(409, "revision_conflict")
    continuation = None
    dialogue = []
    history_grant = None
    if body.image is None and not editing:
        continuation = (previous.generation_context.get("continuation") if previous else await previous_context(db, context.scope))
        if previous is not None:
            dialogue = list(frozen.dialogue)
            history_grant = getattr(frozen.scope, "telegram_history_grant", None)
        elif workspace_dialogue_enabled():
            grant = await web_history_grant(db, context.scope)
            dialogue = await select_dialogue(db, context.scope, telegram_grant=grant)
            if grant is not None and any(turn.get("linked_history") for turn in dialogue):
                history_grant = grant
    scope = context.scope
    if history_grant is not None:
        scope = LinkedHistoryWorkspaceScope(**scope.model_dump(), telegram_history_grant=history_grant)
    if synthetic and (not approved_synthetic_submission(scope, submitted, context.brand)
                      or (previous is not None and not has_synthetic_record(previous))):
        raise WebFailure(403, "feature_disabled")
    saved_scope = scope.model_dump(mode="json")
    generation_context = {"scope": saved_scope, "brand": context.brand,
                          **({"continuation": continuation} if continuation else {}),
                          **freeze_dialogue(dialogue)}
    if synthetic:
        generation_context[SYNTHETIC_PROVENANCE] = synthetic_record(message, saved_scope, generation_context)
    message.generation_context = generation_context
    queued = settings.authenticated_dialogue_enabled() and body.image is None
    if queued:
        from app.services.workspace_queue import enqueue
        await enqueue(db, message, scope)
    if thread.title is None:
        thread.title = "Редактирование документа" if editing else " ".join(body.message.split())[:200]
    thread.updated_at = datetime.now(timezone.utc)
    return message.id, None if queued else context_of(message, dialogue=dialogue), payload


def context_of(message, *, dialogue=None):
    saved = message.generation_context
    if saved is None:
        raise WebFailure(409, "request_conflict")
    return WorkspaceExecutionContext(
        parse_scope(saved["scope"]), saved["brand"], message.input_json,
        saved.get("continuation", {}).get("context", {}),
        tuple(saved.get("dialogue", ()) if dialogue is None else dialogue),
    )


def author_action(outcome, caller_is_author, current):
    if outcome.state in {"queued", "running"}:
        return "poll"
    if not current:
        return "none"
    if outcome.state == "pending":
        return "resubmit_same_key" if caller_is_author else "wait_for_author"
    if outcome.state == "needs_input":
        return "answer_clarification" if caller_is_author else "wait_for_author"
    # A missing receipt or failed continuation can follow paid work.
    if caller_is_author and (outcome.rejected or outcome.reason in {"never_admitted", "cancelled"}):
        return "start_new_request"
    return "none"


async def user_message(db, uid, message, outcome):
    author = threads.author_view(await db.get(User, message.author_id), uid)
    newer = await db.scalar(select(exists().where(WorkspaceMessage.thread_id == message.thread_id,
        WorkspaceMessage.author_id == message.author_id, WorkspaceMessage.request_key == message.request_key,
        WorkspaceMessage.revision > message.revision)))
    return dto.UserMessage(id=message.id, thread_id=message.thread_id, seq=message.seq,
                           created_at=message.created_at, author=author, request_key=message.request_key,
                           revision=message.revision, is_latest_revision=not newer, text=message.input_json["message"],
                           input=message.input_json, state=outcome.state, state_reason=outcome.reason,
                           source_channel=results.source_channel(message))


async def request_message(db, message_id):
    message = await db.get(WorkspaceMessage, message_id)
    if message is None:
        request_id = await db.scalar(select(WorkspaceResultSnapshot.request_id)
                                     .where(WorkspaceResultSnapshot.assistant_id == message_id))
        if request_id is not None:
            message = await db.get(WorkspaceMessage, request_id)
    if message is None:
        raise WebFailure(404, "not_found")
    return message


async def authorized_image(db, uid, message_id, artifact_id):
    message = await request_message(db, message_id)
    await lock_thread(db, uid, message.thread_id)
    snap = await results.snapshot_for(db, message)
    if snap is None or snap.kind != "IMAGE":
        raise WebFailure(404, "not_found")
    image = results.read_image_snapshot(snap)
    if artifact_id not in image.artifact_ids:
        raise WebFailure(404, "not_found")
    return images.artifact_path(message, artifact_id)


async def resolve_key(db, uid, thread_id, key):
    message_id = await db.scalar(select(WorkspaceMessage.id).where(
        WorkspaceMessage.thread_id == thread_id, WorkspaceMessage.author_id == uid,
        WorkspaceMessage.request_key == key).order_by(WorkspaceMessage.revision.desc()).limit(1))
    if message_id is None:
        raise WebFailure(404, "not_found")
    return message_id


async def started_at(db, message, outcome):
    if outcome.state == "running" and (message.generation_context or {}).get("queue_v1"):
        job = await db.get(Job, message.id.hex)
        if job and job.started_at:
            return job.started_at
    return message.created_at


async def execution_result(db, uid, message_id, reader, *, result_only=False):
    message = await request_message(db, message_id)
    thread, _, _ = await lock_thread(db, uid, message.thread_id)
    # A worker or cancellation may have committed while this reader waited.
    await db.refresh(message)
    outcome = await results.inspect(db, message, uid, reader, project=True)
    author = threads.author_view(await db.get(User, message.author_id), uid)
    if result_only:
        if outcome.snapshot is not None:
            return results.project_snapshot(outcome.snapshot, message, author)
        if outcome.state in {"expired", "ambiguous"} or (
            outcome.state == "failed" and message.input_json.get("image") is None
        ):
            raise WebFailure(410, "result_gone")
        raise WebFailure(409, "result_not_ready")
    if (outcome.state == "pending" and uid == message.author_id and not db.info.get("recovery_read")
            and "delegation" not in (message.generation_context or {}).get("scope", {})
            and await spend_journal.slot_busy()):
        outcome.reason = "provider_busy"
    user = await user_message(db, uid, message, outcome)
    action = "none" if db.info.get("recovery_read") else author_action(outcome, user.author.is_self, user.is_latest_revision)
    timeout = settings.WORKFLOW_TIMEOUT_SECONDS if message.input_json.get("image") is not None else settings.GRAPH_TIMEOUT_SECONDS
    return dto.MessageResult(thread_id=thread.id, project_id=thread.project_id, state=outcome.state,
        next_action=action, poll_after_ms=2000 if action == "poll" else None,
        running_overdue=(outcome.state == "running" and datetime.now(timezone.utc) - await started_at(db, message, outcome) >
                         timedelta(seconds=timeout + 30)),
        user_message=user, live_run=outcome.live,
        assistant_message=results.assistant_message(outcome.snapshot, message, user.author) if outcome.snapshot else None)


async def thread_view(db, uid, thread, author, access, reader=None, *, materialize=False):
    message = await latest_message(db, thread.id)
    pointer = None
    if message is not None:
        outcome = await results.inspect(db, message, uid, reader, project=materialize)
        if outcome.state in results.ACTIVE:
            pointer = dto.InFlight(message_id=message.id, request_key=message.request_key, revision=message.revision,
                                   state=outcome.state, started_at=await started_at(db, message, outcome))
    row = (thread, author, await results.last_seq(db, thread.id))
    base = threads.summary(row, uid)
    if await db.scalar(select(WorkspaceTelegramOrigin.id).where(WorkspaceTelegramOrigin.thread_id == thread.id)):
        base.origin_channel = "telegram"
    recovery = db.info.get("recovery_read")
    manage = not recovery and can_manage_thread(uid, thread, access)
    permissions = dto.ThreadPermissions(
        can_submit=not recovery and pointer is None and access.role in {"owner", "editor"} and access.status != "archived",
        can_rename=manage and access.status != "archived",
        can_remove=manage,
    )
    return base.model_copy(update={"in_flight": pointer, "permissions": permissions})


async def read_threads(db, uid, project_id, limit, cursor):
    listing = await threads.list_threads(db, uid, project_id, limit, cursor)
    access = await threads.project_access(db, uid, project_id, "viewer")
    items = []
    for item in listing.items:
        thread, author, _ = await threads.thread_row(db, uid, item.id)
        items.append(await thread_view(db, uid, thread, author, access))
    return dto.ThreadList(items=items, next_cursor=listing.next_cursor)


async def read_thread(db, uid, thread_id):
    thread, author, access = await lock_thread(db, uid, thread_id)
    return await thread_view(db, uid, thread, author, access)


def can_manage_thread(uid, thread, access):
    return access.role == "owner" or (access.role == "editor" and thread.created_by == uid)


async def rename_thread(db, uid, thread_id, title):
    thread, author, access = await lock_thread(db, uid, thread_id)
    if not can_manage_thread(uid, thread, access) or access.status == "archived":
        raise WebFailure(403, "forbidden")
    if thread.title != title:
        thread.title = title
        thread.updated_at = datetime.now(timezone.utc)
    return await thread_view(db, uid, thread, author, access)


async def remove_thread(db, uid, thread_id):
    thread, _, access = await lock_thread(db, uid, thread_id, include_removed=True)
    if not can_manage_thread(uid, thread, access):
        raise WebFailure(403, "forbidden")
    if thread.deleted_at is None:
        # Preserve the claim, snapshots and create key as tombstones. Provider admission
        # already verifies that the thread is visible under the original scope.
        thread.deleted_at = datetime.now(timezone.utc)


async def list_messages(db, uid, thread_id, limit, before, after, reader):
    thread, author, access = await lock_thread(db, uid, thread_id)
    if before is not None and after is not None:
        raise WebFailure(422, "invalid_request")
    summary = await thread_view(db, uid, thread, author, access, reader, materialize=True)
    sequence = union_all(
        select(WorkspaceMessage.id.label("id"), WorkspaceMessage.seq.label("seq"), literal(False).label("assistant"))
        .where(WorkspaceMessage.thread_id == thread_id),
        select(WorkspaceResultSnapshot.id, WorkspaceResultSnapshot.seq, literal(True))
        .where(WorkspaceResultSnapshot.thread_id == thread_id),
    ).subquery()
    query = select(sequence)
    if after is not None:
        query = query.where(sequence.c.seq > after).order_by(sequence.c.seq)
    else:
        if before is not None:
            query = query.where(sequence.c.seq < before)
        query = query.order_by(sequence.c.seq.desc())
    rows = (await db.execute(query.limit(limit))).all()
    if after is None:
        rows.reverse()
    items = []
    for identifier, _, assistant in rows:
        if assistant:
            snapshot = await db.get(WorkspaceResultSnapshot, identifier)
            request = await db.get(WorkspaceMessage, snapshot.request_id)
            submitted_by = threads.author_view(await db.get(User, request.author_id), uid)
            items.append(results.assistant_message(snapshot, request, submitted_by))
        else:
            request = await db.get(WorkspaceMessage, identifier)
            items.append(await user_message(db, uid, request, await results.inspect(db, request, uid)))
    previous = (rows[0].seq if rows and await db.scalar(select(exists().where(sequence.c.seq < rows[0].seq)))
                else None)
    return dto.ThreadMessagesPage(thread=summary, items=items, prev_before_seq=previous)


async def abort_preclaim(db, message_id):
    message = await db.scalar(select(WorkspaceMessage).where(
        WorkspaceMessage.id == message_id).with_for_update().execution_options(populate_existing=True))
    if message is not None and not message.core_claimed:
        message.generation_context = {**message.generation_context, "aborted": True}


async def cancel_pending(db, uid, message_id, reader):
    """Serialize against both Web submission and the atomic core claim."""
    message = await db.get(WorkspaceMessage, message_id)
    if message is None or message.author_id != uid:
        raise WebFailure(404, "not_found")
    await lock_thread(db, uid, message.thread_id, "editor")
    message = await db.scalar(select(WorkspaceMessage).where(
        WorkspaceMessage.id == message_id).with_for_update().execution_options(populate_existing=True))
    saved = message.generation_context or {}
    if "delegation" in saved.get("scope", {}) or message.input_json.get("image") is not None:
        raise WebFailure(409, "request_conflict")
    state = (await results.inspect(db, message, uid)).state
    if state == "queued":
        from app.services.workspace_queue import cancel
        await cancel(db, message)
    elif state == "pending":
        message.generation_context = {**saved, "aborted": True}
    else:
        raise WebFailure(409, "request_conflict")
    await db.flush()
    return await execution_result(db, uid, message_id, reader)


async def execute_prepared(api, context, payload):
    """The request and frozen brand are already committed. No transaction spans a provider call."""
    if context is not None:
        # Browser clients have a durable pending state and explicit same-key recovery.
        # A delegated Telegram delivery relies on the synchronous claim instead.
        if not hasattr(context.scope, "delegation") and await spend_journal.slot_busy():
            return True
        try:
            await api.execute_for_workspace(context, payload)
        except WorkspaceAccessChanged:
            return False
        except web_usage.UsageDenied as exc:
            raise WebFailure(exc.status, exc.code, quota=exc.quota) from None
        except ProviderDispatchPaused:
            # The initial admission check can fail immediately after the claim.
            # Only the durable receipt can determine the response.
            pass
        except CopilotAPIError as exc:
            if exc.status not in {500, 503}:
                raise WebFailure(exc.status, exc.code) from None
            # The persisted receipt is the authority for running/ambiguous state.
    return True
