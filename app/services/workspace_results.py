"""Read-only core status and INSERT-only Workspace result snapshots."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy import func, select

from app import web_workspace_dto as dto
from app.marketing_copilot.api_contracts import RunResponse
from app.marketing_copilot.execution_store import RESPONSE, WORKSPACE_RECEIPT, ExecutionStore
from app.marketing_copilot.service import identity
from app.models import MarketingRun, WorkspaceMessage, WorkspaceResultSnapshot
from app.orchestration_runtime.contracts import WORKFLOW_TYPE
from app.services.workspace_execution import SCOPE_KEY
from app.services import workspace_images as images
from app.web_security import WebFailure

RECOVERY_WINDOW = timedelta(days=7)
ACTIVE = {"pending", "queued", "running"}
GRAPH_STATES = {"COMPLETED": "completed", "COMPLETED_WITH_LIMITATIONS": "completed_with_limitations",
                "FAILED": "failed", "BLOCKED": "blocked"}
RECEIPT_STATES = {"DIRECT_RESULT": "completed", "MODULE_RESULT": "completed",
                  "NEEDS_INPUT": "needs_input", "CONVERSATION": "unsupported", "CHAT_REPLY": "completed"}
UNSUPPORTED = {"schema_version": "web_api.v2", "kind": "UNSUPPORTED", "reason": "conversation_not_available"}


@dataclass
class Outcome:
    state: dto.RequestState
    reason: dto.StateReason | None = None
    snapshot: WorkspaceResultSnapshot | None = None
    live: RunResponse | None = None
    rejected: bool = False


def canonical_hash(payload):
    wire = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(wire.encode()).hexdigest()


async def snapshot_for(db, message):
    return await db.scalar(select(WorkspaceResultSnapshot).where(WorkspaceResultSnapshot.request_id == message.id))


async def last_seq(db, thread_id):
    users = select(func.max(WorkspaceMessage.seq)).where(WorkspaceMessage.thread_id == thread_id).scalar_subquery()
    assistants = (select(func.max(WorkspaceResultSnapshot.seq)).where(WorkspaceResultSnapshot.thread_id == thread_id)
                  .scalar_subquery())
    return await db.scalar(select(func.coalesce(func.greatest(users, assistants), 0)))


async def store_snapshot(db, message, state, kind, payload, source, *, graph):
    """The caller holds the thread lock, including checks before rebuilding a missing snapshot."""
    snapshot = WorkspaceResultSnapshot(
        id=uuid4(), assistant_id=uuid4(), request_id=message.id, thread_id=message.thread_id,
        seq=await last_seq(db, message.thread_id) + 1, state=state, kind=kind, schema_version=payload["schema_version"],
        writer_version="workspace.v1", payload_hash=canonical_hash(payload), payload=payload,
        source_completed_at=source.updated_at.replace(tzinfo=timezone.utc), run_id=source.run_id if graph else None,
    )
    db.add(snapshot)
    await db.flush()
    return snapshot


async def matching_graph(db, message):
    scope = (message.generation_context or {}).get("scope")
    rid = identity("copilot.run.v1", message.author_id, message.request_key)
    graph = await db.get(MarketingRun, rid)
    if scope and graph is not None and graph.input_json.get(SCOPE_KEY) == scope:
        if graph.user_id != message.author_id or graph.workflow_type != WORKFLOW_TYPE:
            raise WebFailure(404, "not_found")
        return graph


def _uncertain_graph_spend(graph):
    # A terminal workflow does not settle a lost provider response. A committed
    # result, including one with optional limitations, remains authoritative.
    calls = graph.input_json.get("responses_retry", {}).get("calls", ())
    return any(call.get("outcome") in {"reserved", "unknown"} or call.get("outcome_unknown") is True
               for call in calls)


async def inspect(db, message, viewer, reader=None, *, project=False):
    """Materialization requires a locked thread. Recovery only reads existing snapshots."""
    if db.info.get("recovery_read"):
        project = False
    saved = await snapshot_for(db, message)
    if saved is not None:
        return Outcome(saved.state, snapshot=saved)
    if message.core_claimed and message.input_json.get("image") is not None:
        state, run = await images.inspect(db, message)
        if state == "completed" and project:
            artifact = await images.image_ids(db, run)
            payload = dto.WorkspaceImageResult(
                artifact_ids=artifact["image_ids"], preset_id=artifact["preset_id"], size=artifact["size"],
            ).model_dump(mode="json")
            saved = await store_snapshot(db, message, state, "IMAGE", payload, run, graph=True)
            return Outcome(state, snapshot=saved)
        return Outcome(state)

    receipt = await db.get(MarketingRun, ExecutionStore.workspace_identity(
        message.author_id, message.request_key, message.revision))
    scope = (message.generation_context or {}).get("scope")
    if receipt is not None and (receipt.user_id != message.author_id or receipt.workflow_type != WORKSPACE_RECEIPT
                                or receipt.input_json.get(SCOPE_KEY) != scope):
        raise WebFailure(404, "not_found")

    response = receipt.state_json.get("response") if receipt else None
    kind = response.get("kind") if isinstance(response, dict) else None
    if kind in RECEIPT_STATES:
        state = RECEIPT_STATES[kind]
        if project and (viewer == message.author_id or kind == "CHAT_REPLY"):
            try:
                payload = ExecutionStore.decode_workspace_response(response).model_dump(mode="json")
            except ValidationError:
                raise WebFailure(503, "temporarily_unavailable") from None
            if kind == "CONVERSATION":
                kind, payload = "UNSUPPORTED", UNSUPPORTED
            saved = await store_snapshot(db, message, state, kind, payload, receipt, graph=False)
        return Outcome(state, snapshot=saved)

    # A process can die after committing the graph but before finalizing its HTTP receipt.
    if message.core_claimed and scope is not None:
        graph = await matching_graph(db, message)
        if graph is not None:
            rid = graph.run_id
            state = GRAPH_STATES.get(graph.status.upper(), "running")
            result = None
            if project:
                if reader is None:
                    raise WebFailure(503, "temporarily_unavailable")
                result = await reader.get_for_owner(message.author_id, rid)
                state = GRAPH_STATES.get(result.status.value, "running")
                if state == "failed" and graph.status.upper() != "FAILED":
                    # The reader uses a separate transaction. The worker may
                    # have committed failure and its receipt since matching_graph.
                    await db.refresh(graph)
            if state == "failed" and _uncertain_graph_spend(graph):
                return Outcome("ambiguous", reason="provider_spend_unknown")
            if result is None or state == "running":
                return Outcome(state, live=result)
            saved = await store_snapshot(db, message, state, "RUN", result.model_dump(mode="json"), graph, graph=True)
            return Outcome(state, snapshot=saved)
    if receipt is not None:
        if receipt.status == "ambiguous" and receipt.state_json.get("outcome") == "rejected":
            return Outcome("failed", rejected=True)
        if receipt.status == "ambiguous":
            reason = receipt.error
            if reason in {"provider_busy", "provider_budget_exhausted", "provider_paused", "provider_refused"}:
                return Outcome("failed", reason=reason)
            if reason in {"provider_journal_unavailable", "provider_spend_unknown"}:
                return Outcome("ambiguous", reason=reason)
            return Outcome("ambiguous")
        return Outcome("running")
    if message.core_claimed:
        return Outcome("expired", reason="receipt_expired")
    if (message.generation_context or {}).get("queue_v1"):
        from app.services.workspace_queue import queued_outcome
        return await queued_outcome(db, message)
    if (message.generation_context or {}).get("aborted") is True:
        return Outcome("expired", reason="never_admitted")
    if datetime.now(timezone.utc) - message.created_at >= RECOVERY_WINDOW:
        return Outcome("expired", reason="recovery_window_elapsed")
    return Outcome("pending")


def decode_snapshot(snapshot):
    kind = snapshot.kind
    schema = snapshot.schema_version
    try:
        if schema == "copilot_api.v1" and kind == "RUN":
            return RunResponse.model_validate_json(json.dumps(snapshot.payload))
        elif schema == "copilot_api.v1" and kind in {"DIRECT_RESULT", "MODULE_RESULT", "NEEDS_INPUT"}:
            decoded = RESPONSE.validate_json(json.dumps(snapshot.payload))
            if decoded.kind != kind:
                raise ValueError("Wrong result kind")
            return decoded
        elif schema == "web_api.v2" and kind == "IMAGE":
            return dto.WorkspaceImageResult.model_validate(snapshot.payload)
        elif schema == "web_chat.v1" and kind == "CHAT_REPLY":
            return dto.WebChatReply.model_validate(snapshot.payload)
        elif schema == "web_api.v2" and kind == "UNSUPPORTED":
            if snapshot.payload != UNSUPPORTED:
                raise ValueError("Wrong unsupported payload")
        else:
            raise WebFailure(409, "result_format_unsupported")
    except (ValueError, ValidationError):
        raise WebFailure(503, "result_unreadable") from None


def project_snapshot(snapshot, request, author):
    """Verify the stored representation before any decoder reads it."""
    if canonical_hash(snapshot.payload) != snapshot.payload_hash:
        raise WebFailure(503, "result_corrupted")
    decode_snapshot(snapshot)
    kind, schema = snapshot.kind, snapshot.schema_version
    source_kind = "workflow_run" if kind == "IMAGE" else ("graph_run" if snapshot.run_id else "receipt")
    return {
        "id": snapshot.id, "message_id": snapshot.assistant_id, "envelope_version": 1, "result_kind": kind,
        "stored": {"schema_version": schema, "payload_sha256": snapshot.payload_hash, "writer_version": snapshot.writer_version},
        "provenance": {"source_kind": source_kind, "run_id": snapshot.run_id,
                       "request_key": request.request_key, "revision": request.revision, "author_user_id": request.author_id,
                       "source_completed_at": snapshot.source_completed_at, "materialized_at": snapshot.created_at},
        "author": author.model_dump(), "presentation": {"schema_version": schema, "decoder": f"{schema}/{kind}",
                                                       "upcasters": [], "payload": snapshot.payload},
    }


def read_image_snapshot(snapshot):
    if canonical_hash(snapshot.payload) != snapshot.payload_hash:
        raise WebFailure(503, "result_corrupted")
    try:
        return dto.WorkspaceImageResult.model_validate(snapshot.payload)
    except ValidationError:
        raise WebFailure(503, "result_unreadable") from None


def source_channel(request):
    scope = (request.generation_context or {}).get("scope") or {}
    return "telegram" if "delegation" in scope else "web"


def assistant_message(snapshot, request, author):
    status, result = "available", None
    try:
        result = project_snapshot(snapshot, request, author)
    except WebFailure as exc:
        status = exc.code.removeprefix("result_")
    return dto.AssistantMessage(id=snapshot.assistant_id, thread_id=request.thread_id, seq=snapshot.seq,
                                created_at=snapshot.created_at, reply_to=request.id, request_key=request.request_key,
                                revision=request.revision, result_status=status, result=result,
                                source_channel=source_channel(request))
