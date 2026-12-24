"""Durable HTTP execution receipts, separate from graph runs and interpretation.

Claims commit before any external work. A crashed/ambiguous claim is never
automatically re-executed: an external provider has no universal exactly-once
contract. Receipts expire after 30 days; keys must not be reused after that window.
Only a NEEDS_INPUT receipt admits a revised payload (the existing clarification
contract). Completed executions are immutable.
"""
import asyncio
from datetime import datetime
import hashlib
import json
import uuid

import httpx
from pydantic import TypeAdapter
from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert

from app.config import settings
from app.llm.provider_admission import (
    ProviderBudgetExhausted, ProviderBusy, ProviderDispatchPaused, ProviderJournalUnavailable, ProviderSpendUnknown,
)
from app.llm.provider_retry import confirmed_refusal
from app.services import native_operation_markers as markers
from app.services.result_commit import fenced_result_write
from app.models import ActiveProjectBinding, MarketingRun, ProjectDiscussionTurn, ProjectSession, User, WorkspaceMessage
from app.services.telegram_brand_selection import SelectionUnavailable
from app.services.workspace_execution import SCOPE_KEY, WorkspaceAccessChanged, require_scope
from app.telegram_request_identity import COPILOT_EXECUTION as WORKFLOW_TYPE, execution_record_id, image_workflow_id
from app.web_workspace_dto import WebChatReply
from .api_contracts import ExecuteRequest, ExecuteResponse
from .api_errors import CopilotAPIError, ProviderUnavailable

REJECTED_TYPE = markers.REJECTED_TYPE
WORKSPACE_RECEIPT = "web_copilot_execution.v1"
RETENTION = markers.RECEIPT_TTL
RESPONSE = TypeAdapter(ExecuteResponse)


def _failure_reason(exc):
    """Persist only bounded state, never exception strings or provider bodies."""
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if isinstance(exc, ProviderBusy):
            return "provider_busy"
        if isinstance(exc, ProviderBudgetExhausted):
            return "provider_budget_exhausted"
        if isinstance(exc, ProviderJournalUnavailable):
            return "provider_journal_unavailable"
        if isinstance(exc, ProviderSpendUnknown):
            return "provider_spend_unknown"
        if isinstance(exc, ProviderDispatchPaused):
            return "provider_paused"
        if isinstance(exc, httpx.HTTPStatusError) and confirmed_refusal(exc.response):
            return "provider_refused"
        if isinstance(exc, (httpx.HTTPError, TimeoutError)):
            return "provider_spend_unknown"
        if not isinstance(exc, (CopilotAPIError, RuntimeError)):
            break
        exc = exc.__cause__


def fingerprint(payload):
    # Omitted vs explicitly empty context has defined precedence in this API.
    wire = payload.model_dump(mode="json", exclude_unset=True)
    return hashlib.sha256(json.dumps(wire, sort_keys=True, ensure_ascii=False,
                                    separators=(",", ":")).encode()).hexdigest()


class ExecutionStore:
    def __init__(self, sessions, *, wait_seconds=30):
        self.sessions, self.wait_seconds = sessions, wait_seconds

    @staticmethod
    def identity(owner, key):
        return execution_record_id(WORKFLOW_TYPE, owner, key)

    async def require_conversation_source(self, owner, key, message, context_version):
        """Check the exact completed native handoff before a synthetic chat send."""
        context = {"context_version": context_version} if context_version is not None else {}
        source = ExecuteRequest(request_key=key, message=message, **context)
        async with self.sessions() as db:
            receipt = await db.get(MarketingRun, self.identity(owner, key))
            if (receipt is None or receipt.user_id != owner or receipt.workflow_type != WORKFLOW_TYPE
                    or receipt.input_json != {"fingerprint": fingerprint(source)}
                    or receipt.status != "completed"
                    or (receipt.state_json or {}).get("response", {}).get("kind") != "CONVERSATION"):
                raise ProviderUnavailable()

    async def _validate_admission(self, session, owner, payload, actor, reference):
        # A completed Copilot receipt can delegate CONVERSATION to ordinary
        # chat. The reverse direction must never create a new Copilot execution.
        from app.services.chat_execution_service import ChatExecutionService
        other_lanes = (ChatExecutionService.identity(actor, payload.request_key),
                       image_workflow_id(owner, payload.request_key))
        used = await session.scalar(select(MarketingRun.run_id).where(
            MarketingRun.user_id == owner, MarketingRun.run_id.in_(other_lanes)).limit(1))
        if used is not None:
            raise CopilotAPIError(409, "request_conflict")
        version = payload.context_version
        draft = await session.scalar(select(MarketingRun).where(
            MarketingRun.user_id == owner, MarketingRun.workflow_type == "project_source_draft.v1",
            MarketingRun.state_json["request_key"].astext == payload.request_key))
        if draft is not None:
            reserved_version = draft.input_json.get("context_version")
            if version != reserved_version:
                raise CopilotAPIError(409, "stale_context")
            from app.services.project_history_service import ProjectHistoryService

            selected = await ProjectHistoryService(None).generation_source(session, actor, draft.state_json["source"]["public_id"])
            if (selected.reference if selected else None) != reference:
                raise SelectionUnavailable()
        if version is not None:
            binding = await session.scalar(select(ActiveProjectBinding).where(
                ActiveProjectBinding.actor_id == actor, ActiveProjectBinding.chat_id == actor).with_for_update())
            # No binding is the initial inactive epoch zero. The caller holds
            # User, so switch cannot create a binding before this admission commits.
            if binding is None:
                stale = version != 0
            else:
                stale = binding.owner_id != owner or binding.session_id is not None or binding.version != version
            if stale:
                raise CopilotAPIError(409, "stale_context")

    async def claim(self, owner, payload, *, reference=None):
        rid, mark, token = self.identity(owner, payload.request_key), fingerprint(payload), uuid.uuid4().hex
        brand = {"web_brand_reference": reference} if reference is not None else {}
        deadline = asyncio.get_running_loop().time() + self.wait_seconds
        while True:
            admission_error = None
            async with self.sessions() as session, session.begin():
                # One owner lock serializes admissions across Copilot, general
                # chat and selected-project lanes, before any external call.
                actor = await session.scalar(select(User.telegram_id).where(User.id == owner).with_for_update())
                used = await session.scalar(select(ProjectDiscussionTurn.turn_id).join(ProjectSession).where(
                    ProjectSession.owner_id == owner, ProjectDiscussionTurn.request_key == payload.request_key).limit(1))
                if used is not None:
                    raise CopilotAPIError(409, "request_conflict")
                tag, protected = None, False
                if settings.NATIVE_OPERATION_MARKERS_ENABLED:
                    if actor is None:
                        raise CopilotAPIError(404, "not_found")
                    now, tag, protected = await markers.prepare(session, owner, rid)
                else:
                    await session.execute(delete(MarketingRun).where(
                        MarketingRun.workflow_type.in_((WORKFLOW_TYPE, REJECTED_TYPE)),
                        MarketingRun.created_at < datetime.utcnow() - RETENTION))
                existing = await session.get(MarketingRun, rid)
                if existing is not None and existing.workflow_type == REJECTED_TYPE:
                    if existing.input_json != {"fingerprint": mark}:
                        # Preserve source-draft version errors even if an old
                        # client omits the reserved epoch on redelivery.
                        await self._validate_admission(session, owner, payload, actor, reference)
                        raise CopilotAPIError(409, "request_conflict")
                    raise CopilotAPIError(409, "stale_context")
                if existing is None and protected:
                    # Commit expired receipt cleanup, including any legacy marker.
                    admission_error = CopilotAPIError(409, "request_conflict")
                elif existing is None or (existing.status == "needs_input" and existing.input_json != {"fingerprint": mark}):
                    if tag is None:
                        await markers.require_unprotected_owner(session, owner)
                    try:
                        await self._validate_admission(session, owner, payload, actor, reference)
                    except CopilotAPIError as exc:
                        if exc.code != "stale_context" or existing is not None:
                            raise
                        # Retain the rejected update identity before returning 409.
                        # A fresh Telegram dispatcher may route its redelivery to
                        # another lane; those lanes already check this same ID.
                        session.add(MarketingRun(run_id=rid, user_id=owner,
                            workflow_type=REJECTED_TYPE, status="rejected",
                            input_json={"fingerprint": mark}, state_json={}))
                        admission_error = exc
                if admission_error is None:
                    won = await session.scalar(insert(MarketingRun).values(run_id=rid, user_id=owner,
                        workflow_type=WORKFLOW_TYPE, status="running", input_json={"fingerprint": mark},
                        state_json={"token": token, **brand},
                        **({"created_at": now} if tag is not None else {})).on_conflict_do_nothing(index_elements=[MarketingRun.run_id])
                        .returning(MarketingRun.run_id))
                    if won:
                        if tag is not None:
                            await markers.remember(session, owner, tag, now)
                        return token, None
                    row = await session.scalar(select(MarketingRun).where(MarketingRun.run_id == rid)
                                               .with_for_update())
                    if row.user_id != owner or row.workflow_type != WORKFLOW_TYPE:
                        raise CopilotAPIError(409, "request_conflict")
                    if row.status == "needs_input" and row.state_json.get("web_brand_reference") != reference:
                        raise SelectionUnavailable()
                    if row.input_json != {"fingerprint": mark}:
                        if row.status != "needs_input":
                            raise CopilotAPIError(409, "request_conflict")
                        if tag is not None:
                            await markers.remember(session, owner, tag, now)
                            # Invalid local confirmation must restore the prior
                            # paid clarification, never release its replay fence.
                            brand["prior_clarification"] = [row.input_json, row.state_json, row.created_at.isoformat()]
                            row.created_at = now
                        row.input_json, row.state_json, row.status = {"fingerprint": mark}, {"token": token, **brand}, "running"
                        return token, None
                    if row.status in {"completed", "needs_input"}:
                        return None, RESPONSE.validate_python(row.state_json["response"])
                    if row.status == "ambiguous":
                        raise ProviderUnavailable()
            if admission_error is not None:
                raise admission_error
            if asyncio.get_running_loop().time() >= deadline:
                # The original call may still complete; never steal its claim.
                raise ProviderUnavailable()
            await asyncio.sleep(0.05)

    @staticmethod
    def workspace_identity(owner, key, revision):
        return execution_record_id(WORKSPACE_RECEIPT, owner, f"{key}:{revision}")

    @staticmethod
    def decode_workspace_response(value):
        if isinstance(value, dict) and value.get("kind") == "CHAT_REPLY":
            return WebChatReply.model_validate(value)
        return RESPONSE.validate_python(value)

    async def claim_workspace(self, scope, payload):
        async with self.sessions() as session, session.begin():
            return await self.claim_workspace_in(session, scope, payload, queued=False)

    async def claim_workspace_in(self, session, scope, payload, *, queued):
        """The caller commits this receipt together with any worker claim."""
        owner = scope.owner_id
        rid = self.workspace_identity(owner, payload.request_key, scope.revision)
        mark, token = fingerprint(payload), uuid.uuid4().hex
        provenance = scope.model_dump(mode="json")
        expected = {"fingerprint": mark, SCOPE_KEY: provenance}
        message, _ = await require_scope(session, owner, scope)
        if queued != bool((message.generation_context or {}).get("queue_v1")):
            raise ProviderUnavailable()
        created = await session.scalar(insert(MarketingRun).values(
            run_id=rid, user_id=owner, workflow_type=WORKSPACE_RECEIPT, status="running",
            input_json=expected, state_json={"token": token},
        ).on_conflict_do_nothing(index_elements=[MarketingRun.run_id]).returning(MarketingRun.run_id))
        if created:
            updated = await session.execute(update(WorkspaceMessage).where(
                WorkspaceMessage.id == scope.message_id, WorkspaceMessage.core_claimed.is_(False),
                WorkspaceMessage.generation_context["aborted"].astext.is_(None),
            ).values(core_claimed=True))
            if updated.rowcount != 1:
                # A lost or deleted receipt is never permission to re-execute.
                raise ProviderUnavailable()
            return token, None
        row = await session.get(MarketingRun, rid)
        if row.user_id != owner or row.workflow_type != WORKSPACE_RECEIPT or row.input_json != expected:
            raise CopilotAPIError(409, "request_conflict")
        if row.status in {"completed", "needs_input"}:
            return None, self.decode_workspace_response(row.state_json["response"])
        # Another claimant owns in-flight work, or an earlier provider outcome is uncertain.
        raise ProviderUnavailable()

    @fenced_result_write
    async def finish(self, owner, payload, token, response=None, *, workspace_scope=None, rejected=False,
                     diagnostic=None, failure=None):
        from app.services.workspace_telegram_delegation import LinkedHistoryWorkspaceScope, TelegramWorkspaceScope

        rid = (self.identity(owner, payload.request_key) if workspace_scope is None else
               self.workspace_identity(owner, payload.request_key, workspace_scope.revision))
        workflow_type = WORKFLOW_TYPE if workspace_scope is None else WORKSPACE_RECEIPT
        expected = {"fingerprint": fingerprint(payload)}
        if workspace_scope is not None:
            expected[SCOPE_KEY] = workspace_scope.model_dump(mode="json")
        access_changed = False
        async with self.sessions() as session, session.begin():
            delegated_reply = (isinstance(workspace_scope, (TelegramWorkspaceScope, LinkedHistoryWorkspaceScope))
                               and response is not None)
            if delegated_reply or (workspace_scope is not None and getattr(response, "kind", None) == "CHAT_REPLY"):
                try:
                    await require_scope(session, owner, workspace_scope)
                except WorkspaceAccessChanged:
                    access_changed, response = True, None
            row = await session.scalar(select(MarketingRun).where(
                MarketingRun.run_id == rid).with_for_update())
            if (row is None or row.user_id != owner or row.workflow_type != workflow_type
                    or row.input_json != expected
                    or row.status != "running" or row.state_json.get("token") != token):
                raise CopilotAPIError(409, "request_conflict")
            if response is None:
                # Older readers must still fence this key and must never
                # interpret a new receipt status as an in-progress request.
                row.status = "ambiguous"
                row.state_json = {"outcome": "rejected"} if rejected else {}
                if workspace_scope is not None and not rejected:
                    # Preserve the exact no-result state used by offline
                    # investigation and erasure. This label is never evidence.
                    row.error = _failure_reason(failure)
                if rejected and diagnostic:
                    row.state_json = {**row.state_json, "diagnostic": {
                        **diagnostic, "correlation_id": rid, "attempts": 1,
                    }}
            else:
                wire = response.model_dump(mode="json")
                if workspace_scope is None:
                    RESPONSE.validate_python(wire)
                else:
                    self.decode_workspace_response(wire)
                row.status = "needs_input" if response.kind == "NEEDS_INPUT" else "completed"
                # Keep the exact fingerprint-only input contract unchanged. Display metadata
                # is immutable receipt state and never becomes model instructions.
                message = getattr(payload, "message", "")
                title = " ".join(message.split())[:140] if isinstance(message, str) else ""
                if workspace_scope is not None:
                    from app.services.workspace_dialogue import is_document_edit_request
                    if is_document_edit_request(message):
                        title = "Редактирование документа"
                brand = {k: row.state_json[k] for k in ("web_brand_reference",) if k in row.state_json}
                row.state_json = {"response": wire, "history_title": title or "Сохранённый запрос", **brand}
        if access_changed:
            raise WorkspaceAccessChanged()

    async def get(self, owner, key):
        async with self.sessions() as session:
            row = await session.get(MarketingRun, self.identity(owner, key))
            now = await markers.utc_now(session) if settings.NATIVE_OPERATION_MARKERS_ENABLED else datetime.utcnow()
            if (row is None or row.user_id != owner or row.workflow_type != WORKFLOW_TYPE
                    or row.created_at < now - RETENTION):
                raise CopilotAPIError(404, "not_found")
            if row.status not in {"completed", "needs_input"}:
                raise ProviderUnavailable()
            return RESPONSE.validate_python(row.state_json["response"])

    async def abandon_validation(self, owner, payload, token):
        """Only local confirmation validation failures occur before provider I/O."""
        async with self.sessions() as session, session.begin():
            rid = self.identity(owner, payload.request_key)
            await session.scalar(select(User.id).where(User.id == owner).with_for_update())
            row = await session.scalar(select(MarketingRun).where(
                MarketingRun.run_id == rid, MarketingRun.user_id == owner, MarketingRun.workflow_type == WORKFLOW_TYPE,
                MarketingRun.status == "running", MarketingRun.state_json["token"].astext == token).with_for_update())
            if row is None:
                return
            prior = row.state_json.get("prior_clarification")
            if prior is not None:
                row.input_json, row.state_json, created = prior
                row.created_at = datetime.fromisoformat(created)
                row.status = "needs_input"
                return
            if settings.NATIVE_OPERATION_MARKERS_ENABLED:
                await markers.forget(session, owner, rid)
            await session.delete(row)
