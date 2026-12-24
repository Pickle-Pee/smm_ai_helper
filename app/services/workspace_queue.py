"""One PostgreSQL lane for newly accepted authenticated Workspace text.

The existing message owns the input. Job owns acceptance, the execution receipt
owns the one-way generation claim. Lease expiry never authorizes another POST.
"""
from datetime import datetime, timedelta, timezone
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import func, select

from app.config import settings
from app.llm import spend_journal as journal
from app.llm.provider_admission import (
    ProviderDispatchPaused, ProviderJournalUnavailable, ProviderSpendUnknown, check_provider_admission,
)
from app.marketing_copilot.api_errors import CopilotAPIError
from app.marketing_copilot.execution_store import ExecutionStore, WORKSPACE_RECEIPT
from app.models import Job, JobExecution, JobStatus, MarketingRun, Project, WorkspaceMessage, WorkspaceThread
from app.services import web_usage, workspace_requests as requests, workspace_results as results
from app.services.job_persistence_service import JobPersistenceService
from app.services.worker_drain_service import claim_admitted, end_attempt, record_attempt
from app.services.workspace_execution import WorkspaceAccessChanged, _workspace_identity, brand_fields, require_scope
from app.web_security import WebFailure

KIND = "workspace.request"
jobs = JobPersistenceService()
UNCERTAIN = {"provider_spend_unknown", "provider_journal_unavailable"}


def _authority():
    return journal.digest([settings.PROVIDER_JOURNAL_PIN, settings.PROVIDER_RECOVERY_EPOCH, journal.pricing()])


async def _snapshot(db, message, scope):
    version = await db.scalar(select(Project.version).where(Project.id == scope.project_id))
    return journal.digest([message.input_json, message.generation_context, version, settings.WEB_USAGE_ENABLED])


async def enqueue(db, message, scope):
    message.generation_context = {**message.generation_context, "queue_v1": True}
    identity = await _workspace_identity(db, scope, message)
    await jobs.create_job(db, job_id=message.id.hex, user_id=message.author_id, kind=KIND, payload_json={
        "operation": identity.operation, "snapshot": await _snapshot(db, message, scope), "authority": _authority(),
    })
    db.add(JobExecution(job_id=message.id.hex))


async def queued_outcome(db, message):
    job = await db.get(Job, message.id.hex)
    if not job or job.kind != KIND or job.user_id != message.author_id:
        return results.Outcome("ambiguous")
    if job.status == JobStatus.FAILED:
        if job.error in {"cancelled", "recovery_window_elapsed"}:
            return results.Outcome("expired", reason=job.error)
        if job.error in UNCERTAIN:
            return results.Outcome("ambiguous", reason=job.error)
        return results.Outcome("failed", reason=job.error if job.error in {"context_changed", "provider_paused"} else None)
    if job.status != JobStatus.PENDING:
        return results.Outcome("ambiguous")
    if datetime.now(timezone.utc) - message.created_at >= results.RECOVERY_WINDOW:
        return results.Outcome("expired", reason="recovery_window_elapsed")
    return results.Outcome("queued")


async def _stop(db, job, reason):
    # Job lifecycle requires a start even for local rejection. Only a core
    # receipt means generation started. Both transitions commit together.
    await jobs.transition_job(db, job.job_id, job.version, JobStatus.RUNNING)
    await jobs.transition_job(db, job.job_id, job.version, JobStatus.FAILED, error=reason)


async def cancel(db, message):
    job = await db.get(Job, message.id.hex, with_for_update=True, populate_existing=True)
    if not job or job.kind != KIND or job.user_id != message.author_id or job.status != JobStatus.PENDING:
        raise WebFailure(409, "request_conflict")
    await _stop(db, job, "cancelled")
    message.generation_context = {**message.generation_context, "aborted": True}


async def validate_snapshot(db, message, scope, *, dispatch=False, token=None, graph=False):
    job = await db.get(Job, message.id.hex)
    if (not settings.authenticated_dialogue_enabled() or not job or job.kind != KIND
            or job.user_id != message.author_id or message.input_json.get("image") is not None
            or not message.generation_context.get("queue_v1") or message.generation_context.get("aborted")
            or job.payload_json.get("snapshot") != await _snapshot(db, message, scope)
            or job.payload_json.get("operation") != (await _workspace_identity(db, scope, message)).operation):
        raise WorkspaceAccessChanged()
    if job.payload_json.get("authority") != _authority():
        raise ProviderDispatchPaused("Workspace authorization changed")
    if dispatch:
        if not message.core_claimed or job.status not in {JobStatus.RUNNING, JobStatus.SUCCEEDED}:
            raise WorkspaceAccessChanged()
        if graph:
            if await results.matching_graph(db, message) is None:
                raise WorkspaceAccessChanged()
        else:
            lease = await db.get(JobExecution, message.id.hex)
            if (not token or not lease or lease.claim_token != token
                    or lease.lease_until <= datetime.now(timezone.utc)):
                raise WorkspaceAccessChanged()
    await web_usage.recheck_workspace_limits(db, scope.org_id, message)


async def _preflight(db, message):
    context = await requests.resume_context(db, message)
    scope = context.scope
    if scope.message_id != message.id or hasattr(scope, "delegation"):
        raise WorkspaceAccessChanged()
    _, brand = await require_scope(db, message.author_id, scope)
    if context.brand != brand_fields(brand):
        raise WorkspaceAccessChanged()
    await validate_snapshot(db, message, scope)
    requests.check_document_edit(message.input_json)
    return context, requests.copilot_payload(message.request_key, message.input_json)


def _head():
    # Keep one active Workspace execution across worker replicas. Hints cannot
    # reorder the FIFO. Other lanes still use the independent dispatch fence.
    return (select(Job).where(Job.kind == KIND, Job.status.in_([JobStatus.PENDING, JobStatus.RUNNING]))
            .order_by((Job.status == JobStatus.RUNNING).desc(), Job.created_at, Job.job_id).limit(1))


async def _probe(operation):
    try:
        await check_provider_admission()
        if not await journal.queue_ready(operation):
            return "provider_busy"
    except ProviderSpendUnknown:
        return "provider_spend_unknown"
    except ProviderJournalUnavailable:
        return "provider_journal_unavailable"
    except ProviderDispatchPaused:
        return "provider_paused"


class WorkspaceWorker:
    @classmethod
    def production(cls, sessions, graph_queue):
        from app.marketing_copilot.production import build_production_copilot_api

        return cls(sessions, build_production_copilot_api(sessions=sessions, queue=graph_queue))

    def __init__(self, sessions, api):
        self.sessions, self.api = sessions, api

    async def once(self, job_id=None):
        async with self.sessions() as db:
            job = await db.scalar(_head())
            if job is None:
                return False
            candidate, operation = job.job_id, job.payload_json.get("operation")
        if job.status == JobStatus.RUNNING:
            return await self._finish(candidate, expired=True)
        reason = await _probe(operation) if operation else "context_changed"
        if reason == "provider_busy" and datetime.now(timezone.utc) - job.created_at < results.RECOVERY_WINDOW:
            return False
        async with self.sessions() as db, db.begin():
            if not await claim_admitted(db):
                return False
            # Replicas can observe concurrent enqueues in different commit order.
            # Serialize only promotion, then confirm the oldest visible candidate.
            if not await db.scalar(select(func.pg_try_advisory_xact_lock(684126, 1))):
                return False
            head = await db.scalar(_head())
            if not head or head.job_id != candidate or head.status != JobStatus.PENDING:
                return False
            # Order thread -> message -> job as on the cancel path. Do not
            # retain a transaction across journal I/O or generation.
            mid = UUID(hex=candidate)
            await db.execute(select(WorkspaceThread.id).join(WorkspaceMessage).where(
                WorkspaceMessage.id == mid).with_for_update(of=WorkspaceThread))
            message = await db.get(WorkspaceMessage, mid, with_for_update=True)
            job = await db.get(Job, candidate, with_for_update=True, populate_existing=True)
            if not job or job.status != JobStatus.PENDING or job.kind != KIND:
                return False
            if message is None or message.author_id != job.user_id:
                await _stop(db, job, "context_changed")
                return True
            lease = await db.get(JobExecution, candidate, with_for_update=True)
            if (not lease or lease.claim_token or lease.attempts or message.core_claimed
                    or operation != job.payload_json.get("operation")):
                await _stop(db, job, "provider_spend_unknown")
                return True
            if datetime.now(timezone.utc) - message.created_at >= results.RECOVERY_WINDOW:
                await _stop(db, job, "recovery_window_elapsed")
                return True
            if reason == "provider_busy":
                return False
            if reason:
                await _stop(db, job, reason)
                return True
            try:
                if (await results.inspect(db, message, message.author_id)).state != "queued":
                    await _stop(db, job, "provider_spend_unknown")
                    return True
                context, payload = await _preflight(db, message)
                self.api.validate_workspace(context, payload)
            except ProviderDispatchPaused:
                await _stop(db, job, "provider_paused")
                return True
            except (WorkspaceAccessChanged, web_usage.UsageDenied, WebFailure, CopilotAPIError, ValidationError, KeyError):
                await _stop(db, job, "context_changed")
                return True
            token, _ = await self.api.executions.claim_workspace_in(db, context.scope, payload, queued=True)
            await jobs.transition_job(db, candidate, job.version, JobStatus.RUNNING)
            lease.attempts += 1
            lease.claim_token = token
            record_attempt(db, candidate, token)
            lease.lease_until = datetime.now(timezone.utc) + timedelta(seconds=settings.GRAPH_LEASE_SECONDS)
        try:
            await self.api.execute_claimed_workspace(context, payload, token)
        except (WorkspaceAccessChanged, web_usage.UsageDenied, CopilotAPIError, ProviderDispatchPaused):
            pass  # The committed core receipt is authoritative.
        finally:
            await self._finish(candidate, token=token)
        return True

    async def _finish(self, job_id, *, token=None, expired=False):
        async with self.sessions() as db, db.begin():
            if not expired:
                await end_attempt(db, job_id, token)
            await db.execute(select(WorkspaceThread.id).join(WorkspaceMessage).where(
                WorkspaceMessage.id == UUID(hex=job_id)).with_for_update(of=WorkspaceThread))
            job = await db.get(Job, job_id, with_for_update=True)
            if job is None or job.status != JobStatus.RUNNING:
                return False
            lease = await db.get(JobExecution, job_id, with_for_update=True)
            if expired:
                if lease and lease.lease_until and lease.lease_until > datetime.now(timezone.utc):
                    return False
            elif not lease or lease.claim_token != token:
                return False
            message = await db.get(WorkspaceMessage, UUID(hex=job_id))
            receipt = None
            if message is not None:
                rid = ExecutionStore.workspace_identity(job.user_id, message.request_key, message.revision)
                receipt = await db.get(MarketingRun, rid, with_for_update=True)
            if (receipt and receipt.user_id == job.user_id and receipt.workflow_type == WORKSPACE_RECEIPT
                    and receipt.status == "running" and (not lease or receipt.state_json.get("token") == lease.claim_token)):
                # Crash or lost completion. Fence a late writer, never steal the claim.
                receipt.status, receipt.state_json, receipt.error = "ambiguous", {}, "provider_spend_unknown"
            graph = await results.matching_graph(db, message) if message is not None else None
            if graph or (receipt and receipt.status in {"completed", "needs_input"}):
                if not graph:
                    try:
                        await requests.lock_thread(db, message.author_id, message.thread_id)
                    except WebFailure:
                        pass  # Hidden thread or revoked author. Retain the protected receipt.
                    else:
                        await results.inspect(db, message, message.author_id, project=True)
                await jobs.transition_job(db, job_id, job.version, JobStatus.SUCCEEDED, result_json={})
            else:
                await jobs.transition_job(db, job_id, job.version, JobStatus.FAILED, error="execution_failed")
            if lease:
                lease.claim_token = lease.lease_until = None
            return True
