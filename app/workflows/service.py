from __future__ import annotations

import copy
import hashlib
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert

from app.services.native_operation_markers import blocks_other_lane
from app.config import settings
from app.db import AsyncSessionLocal
from app.llm.provider_retry import retry_available_at
from app.llm.telemetry import provider_execution_remaining
from app.services.result_commit import fenced_result_write
from app.models import BrandProfile, Job, JobExecution, JobStatus, MarketingArtifact, MarketingRun, ProjectDiscussionTurn, User, UserPreferredName, WorkflowDelivery
from app.services.brand_profile_service import BrandProfileService
from app.services.identity_service import IdentityService
from app.services.telegram_onboarding import next_step
from app.services.telegram_brand_selection import SelectedBrandContext, require_generation_reference
from app.services.job_persistence_service import JobPersistenceService
from app.services.workspace_execution import SCOPE_KEY, require_scope
from app.workflows.workspace_image import WORKSPACE_IMAGE, run_id as workspace_image_id
from app.services.worker_drain_service import claim_admitted, record_attempt, end_attempt, release_attempt
from app.telegram_request_identity import CHAT_EXECUTION, COPILOT_EXECUTION, IMAGE_WORKFLOW, execution_record_id, image_workflow_id
from app.workflows.schemas import BusinessInput, StartImageRequest, StartRequest


onboarding_log = logging.getLogger("telegram_onboarding")
FIXED_WORKFLOW = "marketing_mvp.v1"
IMAGE_OUTCOME_UNKNOWN = "Не удалось подтвердить генерацию изображения. Повторный запуск автоматически не выполняется."
RESPONSES_RETRY_DEADLINE = "Провайдер временно ограничил запросы. Допустимое время повтора превышает срок выполнения шага."
RESPONSES_OUTCOME_UNKNOWN = "Не удалось сохранить подтверждённый результат шага. Повторный запуск автоматически не выполняется."


def utcnow():
    return datetime.now(timezone.utc)


def stable_id(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:32]


def _image_attempt_may_have_run(lease, job, run) -> bool:
    # Standalone image jobs reserve the whole operation at claim. Creative
    # reserves after text/brief planning, immediately before image generation.
    return (job.workflow_step == "image" and lease.attempts > 0) or (
        (run.state_json or {}).get("creative_image_job_id") == job.job_id
    )


def _responses_checkpoint(job, run) -> dict:
    saved = (run.state_json or {}).get("fixed_responses", {})
    return saved if saved.get("job_id") == job.job_id else {}


def _responses_attempt_may_have_run(checkpoint) -> bool:
    return bool(checkpoint) and (
        checkpoint["earlier_call_may_have_run"] or checkpoint["outcome"] != "safe_retry"
        or checkpoint.get("retry_basis") not in {"before_send", "explicit_refusal"}
    )


class WorkflowError(ValueError):
    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class WorkItem:
    job_id: str
    run_id: str
    step: str
    token: str
    snapshot: dict
    artifacts: dict
    web_brand_reference: dict | None = None
    workspace_scope: dict | None = None


class MarketingWorkflowService:
    def __init__(self, sessions=AsyncSessionLocal, *, queue=None, clock=utcnow):
        self.sessions, self.queue, self.clock = sessions, queue, clock
        self.jobs = JobPersistenceService(clock)

    @staticmethod
    async def _user(session, actor):
        await session.execute(insert(User).values(telegram_id=actor).on_conflict_do_nothing(index_elements=[User.telegram_id]))
        return await session.scalar(select(User).where(User.telegram_id == actor).with_for_update())

    async def _owned(self, session, actor, run_id, *, lock=False, include_images=False):
        allowed_types = (FIXED_WORKFLOW, IMAGE_WORKFLOW) if include_images else (FIXED_WORKFLOW,)
        query = select(MarketingRun).join(User).where(
            MarketingRun.run_id == run_id, User.telegram_id == actor,
            MarketingRun.workflow_type.in_(allowed_types),
        )
        if lock:
            query = query.with_for_update(of=MarketingRun)
        run = await session.scalar(query.execution_options(populate_existing=True))
        if run is None:
            raise WorkflowError("Проект не найден.", 404)
        return run

    async def _enqueue(self, session, run, step):
        job_id = stable_id(f"{run.run_id}:{step}")
        existing = await session.get(Job, job_id)
        if existing is not None:
            return job_id
        await self.jobs.create_job(session, kind="marketing.step", marketing_run_id=run.run_id,
                                   workflow_step=step, job_id=job_id,
                                   payload_json={"schema_version": "workflow_job.v1", "step": step, "run_id": run.run_id})
        session.add(JobExecution(job_id=job_id, available_at=self.clock()))
        run.status, run.current_step, run.error = "queued", step, None
        run.updated_at = self.clock().replace(tzinfo=None)
        return job_id

    @staticmethod
    def missing(snapshot):
        return [field for field in ("product", "audience", "goal") if not snapshot.get(field)]

    async def _wake(self, job_id):
        if self.queue and job_id:
            await self.queue.wake(job_id)  # best effort; DB scan is authoritative

    async def start(self, actor: int, request: StartRequest, *, selected=None):
        job_id = None
        async with self.sessions() as session, session.begin():
            user = await self._user(session, actor)
            run_id = stable_id(f"marketing_mvp:{user.id}:{request.request_key}")
            run = await session.get(MarketingRun, run_id)
            raw = request.model_dump(mode="json")
            if run:
                if run.state_json.get("request") != raw:
                    raise WorkflowError("Ключ запроса уже использован с другими данными.")
            else:
                reference = selected.reference if selected else None
                await require_generation_reference(session, actor, reference)
                if selected is not None:
                    brand = selected.fields
                else:
                    profile = await BrandProfileService.get_by_user_id(session, user.id)
                    brand = BrandProfileService.to_context(profile)
                snapshot = {
                    "schema_version": "business_snapshot.v1", "telegram_id": actor,
                    "competitor_url": request.competitor_url,
                    "product": (request.product if selected is None else None) or brand.get("product_description", ""),
                    "audience": (request.audience if selected is None else None) or brand.get("audience", ""),
                    "goal": (request.goal if selected is None else None) or "; ".join(brand.get("goals", []) or []),
                    "brand": brand, "captured_at": self.clock().isoformat(),
                }
                run = MarketingRun(run_id=run_id, user_id=user.id, workflow_type=FIXED_WORKFLOW,
                                   status="needs_input", current_step="analysis", input_json=snapshot,
                                   state_json={"request": raw, **({"web_brand_reference": reference} if reference else {})})
                session.add(run)
                await session.flush()
                if not self.missing(snapshot):
                    job_id = await self._enqueue(session, run, "analysis")
        await self._wake(job_id)
        return await self.status(actor, run_id)

    async def enqueue_workspace_image(self, db, message, context, payload: StartImageRequest):
        """The Web caller holds the admission locks and commits the message and job together."""
        scope = context.scope
        await require_scope(db, scope.owner_id, scope)
        provenance = scope.model_dump(mode="json")
        identifier = workspace_image_id(scope.owner_id, scope.request_key)
        raw = payload.model_dump(mode="json", exclude={"request_key"}, exclude_none=True)
        run = MarketingRun(run_id=identifier, user_id=scope.owner_id, workflow_type=WORKSPACE_IMAGE,
                           status="queued", input_json={**raw, "brand": context.brand, SCOPE_KEY: provenance},
                           state_json={"request": raw})
        db.add(run)
        await db.flush()
        job_id = await self._enqueue(db, run, "image")
        message.core_claimed = True
        return job_id

    async def wake_workspace_image(self, job_id):
        await self._wake(job_id)

    @staticmethod
    async def check_image_admission(session, actor, user, key, reference):
        """Both image entry points hold the same owner lock before dispatch."""
        receipts = (execution_record_id(COPILOT_EXECUTION, user.id, key),
                    execution_record_id(CHAT_EXECUTION, actor, key))
        prior_run = await session.scalar(select(MarketingRun.run_id).where(
            MarketingRun.user_id == user.id, MarketingRun.run_id.in_(receipts)).limit(1))
        prior_turn = await session.scalar(select(ProjectDiscussionTurn.turn_id).where(
            ProjectDiscussionTurn.actor_id == actor, ProjectDiscussionTurn.request_key == key).limit(1))
        if (prior_run is not None or prior_turn is not None
                or await blocks_other_lane(session, user.id, key)):
            raise WorkflowError("Ключ запроса уже использован для другого действия.")
        await require_generation_reference(session, actor, reference)

    async def start_image(self, actor: int, request: StartImageRequest, brand: dict | SelectedBrandContext):
        job_id = None
        async with self.sessions() as session, session.begin():
            user = await self._user(session, actor)
            key = request.request_key
            run_id = image_workflow_id(user.id, key)
            selected = brand if isinstance(brand, SelectedBrandContext) else None
            reference = selected.reference if selected else None
            raw = request.model_dump(mode="json", exclude={"request_key"}, exclude_none=True)
            run = await session.get(MarketingRun, run_id)
            if run is None:
                await self.check_image_admission(session, actor, user, key, reference)
                snapshot = {"telegram_id": actor, "brand": selected.fields if selected else brand, **raw}
                state = {"request": raw, **({"web_brand_reference": reference} if reference else {})}
                run = MarketingRun(run_id=run_id, user_id=user.id, workflow_type=IMAGE_WORKFLOW,
                                   status="queued", input_json=snapshot, state_json=state)
                session.add(run)
                await session.flush()
                job_id = await self._enqueue(session, run, "image")
            elif (run.user_id != user.id or run.workflow_type != IMAGE_WORKFLOW
                  or run.state_json.get("request") != raw):
                raise WorkflowError("Ключ запроса уже использован с другими данными.")
        await self._wake(job_id)
        return await self.status(actor, run_id)

    async def context(self, actor, run_id, values: BusinessInput):
        job_id = None
        async with self.sessions() as session, session.begin():
            run = await self._owned(session, actor, run_id, lock=True)
            if run.status != "needs_input":
                # A repeated submitted context cannot mutate an executing run.
                if any(v and run.input_json.get(k) != v for k, v in values.model_dump().items()):
                    raise WorkflowError("Контекст выполняемого проекта уже зафиксирован.")
            else:
                await require_generation_reference(session, actor, run.state_json.get("web_brand_reference"))
                run.input_json = {**run.input_json, **{k: v for k, v in values.model_dump().items() if v}}
                if not self.missing(run.input_json):
                    job_id = await self._enqueue(session, run, "analysis")
        await self._wake(job_id)
        return await self.status(actor, run_id)

    async def save_preferred_name(
        self, actor: int, display_name: str, *, replace: bool, answer_message_id: int | None = None,
    ) -> str:
        async with self.sessions() as session, session.begin():
            user = await self._user(session, actor)
            if await IdentityService.resolve_telegram_user_id(session, actor) != user.id:
                raise WorkflowError("Identity unavailable", 503)
            name = await session.get(UserPreferredName, user.id)
            if name is None:
                session.add(UserPreferredName(user_id=user.id, display_name=display_name,
                                              last_onboarding_message_id=answer_message_id))
                await session.flush()
            elif answer_message_id is not None and answer_message_id <= (name.last_onboarding_message_id or 0):
                return "replayed"
            elif replace:
                name.display_name = display_name
                if answer_message_id is not None:
                    name.last_onboarding_message_id = answer_message_id
            following = await next_step(session, user.id)
        if name is None:
            onboarding_log.info("event=answer_saved step=name next_step=%s", following)
        return following

    async def set_profile(self, actor, values, onboarding_step=None, *, answer_message_id=None):
        async with self.sessions() as session:
            user = await self._user(session, actor)
            if onboarding_step is not None:
                if await IdentityService.resolve_telegram_user_id(session, actor) != user.id:
                    raise WorkflowError("Identity unavailable", 503)
                name = await session.get(UserPreferredName, user.id)
                if (name is not None and answer_message_id is not None
                        and answer_message_id <= (name.last_onboarding_message_id or 0)):
                    return {"step": "replayed"}
                current = await next_step(session, user.id)
                if current != onboarding_step:
                    return {"step": current}
                if name is not None and answer_message_id is not None:
                    name.last_onboarding_message_id = answer_message_id
            # BrandProfileService explicitly owns this isolated transaction.
            profile = await BrandProfileService.upsert_for_user(session, user.id, values)
            if onboarding_step is not None:
                following = await next_step(session, user.id)
                onboarding_log.info("event=answer_saved step=%s next_step=%s", onboarding_step, following)
                return {"step": following}
            return BrandProfileService.to_context(profile)

    async def continue_run(self, actor, run_id, action):
        if action not in {"creative", "mentor"}:
            raise WorkflowError("Неизвестный шаг.", 422)
        async with self.sessions() as session, session.begin():
            run = await self._owned(session, actor, run_id, lock=True)
            predecessor = "analysis" if action == "creative" else "creative"
            exists = await session.scalar(select(MarketingArtifact.id).where(
                MarketingArtifact.run_id == run_id, MarketingArtifact.artifact_key == predecessor,
            ))
            if exists is None:
                raise WorkflowError("Сначала завершите предыдущий шаг.")
            if await session.get(Job, stable_id(f"{run_id}:{action}")) is None:
                await require_generation_reference(session, actor, run.state_json.get("web_brand_reference"))
            job_id = await self._enqueue(session, run, action)
        await self._wake(job_id)
        return await self.status(actor, run_id)

    async def status(self, actor, run_id):
        async with self.sessions() as session:
            run = await self._owned(session, actor, run_id, include_images=True)
            artifacts = (await session.scalars(select(MarketingArtifact).where(MarketingArtifact.run_id == run_id))).all()
            jobs = (await session.scalars(select(Job).where(Job.marketing_run_id == run_id).order_by(Job.created_at))).all()
            delivery = (await session.scalars(select(WorkflowDelivery).join(Job).where(Job.marketing_run_id == run_id))).all()
            return {
                "run_id": run_id, "status": run.status, "current_step": run.current_step, "error": run.error,
                "missing_fields": self.missing(run.input_json) if run.status == "needs_input" else [],
                "artifacts": {a.artifact_key: a.payload_json for a in artifacts},
                "jobs": [{"job_id": j.job_id, "step": j.workflow_step, "status": j.status.value, "error": j.error} for j in jobs],
                "delivery": [{"id": d.delivery_id, "status": d.status, "part": d.part,
                              "outcome_unknown": d.status == "failed" and bool(d.payload_json.get("dispatch_started"))}
                             for d in delivery],
            }

    async def recent(self, actor):
        async with self.sessions() as session:
            runs = (await session.scalars(select(MarketingRun).join(User).where(
                User.telegram_id == actor, MarketingRun.workflow_type.in_((FIXED_WORKFLOW, IMAGE_WORKFLOW)),
                MarketingRun.current_step.is_distinct_from("direct_image"),
            ).order_by(MarketingRun.created_at.desc()).limit(10))).all()
            return [{"run_id": r.run_id, "status": r.status, "step": r.current_step} for r in runs]

    async def retry_delivery(self, actor, run_id):
        async with self.sessions() as session, session.begin():
            await self._owned(session, actor, run_id, lock=True, include_images=True)
            rows = (await session.scalars(select(WorkflowDelivery).join(Job).where(
                Job.marketing_run_id == run_id, WorkflowDelivery.status == "failed",
            ).with_for_update(of=WorkflowDelivery))).all()
            for row in rows:
                if row.payload_json.get("dispatch_started"):
                    continue
                row.status, row.attempts, row.error = "pending", 0, None
                row.available_at = self.clock()
        return await self.status(actor, run_id)

    async def claim(self, job_id=None):
        async with self.sessions() as session, session.begin():
            if not await claim_admitted(session):
                return None
            now = self.clock()
            query = select(JobExecution).join(Job).where(
                Job.kind == "marketing.step", Job.status.in_([JobStatus.PENDING, JobStatus.RUNNING]),
                JobExecution.available_at <= now,
                or_(JobExecution.lease_until.is_(None), JobExecution.lease_until <= now),
            )
            if job_id:
                query = query.where(Job.job_id == job_id)
            lease = await session.scalar(query.order_by(JobExecution.available_at, JobExecution.job_id)
                                         .with_for_update(of=JobExecution, skip_locked=True).limit(1))
            if lease is None:
                return None
            job = await session.get(Job, lease.job_id)
            if job.status is JobStatus.PENDING:
                job = await self.jobs.transition_job(session, job.job_id, job.version, JobStatus.RUNNING)
            run = await session.get(MarketingRun, job.marketing_run_id)
            if _image_attempt_may_have_run(lease, job, run):
                await self._fail_locked(session, lease, job, run, IMAGE_OUTCOME_UNKNOWN)
                return None
            checkpoint = _responses_checkpoint(job, run)
            if checkpoint.get("outcome") == "retry_deadline":
                await self._fail_locked(session, lease, job, run, RESPONSES_RETRY_DEADLINE)
                return None
            if _responses_attempt_may_have_run(checkpoint):
                await self._fail_locked(session, lease, job, run, RESPONSES_OUTCOME_UNKNOWN)
                return None
            if lease.attempts >= 3:
                await self._fail_locked(session, lease, job, run, "Лимит попыток исчерпан после остановки worker. Создайте новый запрос.")
                return None
            lease.attempts += 1
            lease.claim_token = uuid.uuid4().hex
            lease.lease_until = now + timedelta(seconds=settings.WORKFLOW_TIMEOUT_SECONDS + 30)
            record_attempt(session, job.job_id, lease.claim_token)
            run.status, run.current_step = "running", job.workflow_step
            artifacts = (await session.scalars(select(MarketingArtifact).where(MarketingArtifact.run_id == run.run_id))).all()
            return WorkItem(job.job_id, run.run_id, job.workflow_step, lease.claim_token,
                            copy.deepcopy(run.input_json), {a.artifact_key: copy.deepcopy(a.payload_json) for a in artifacts},
                            copy.deepcopy(run.state_json.get("web_brand_reference")),
                            copy.deepcopy(run.input_json[SCOPE_KEY]) if run.workflow_type == WORKSPACE_IMAGE else None)

    async def release_attempt(self, item):
        await release_attempt(self.sessions, item.job_id, item.token)

    async def _active(self, session, item):
        lease = await session.scalar(select(JobExecution).where(JobExecution.job_id == item.job_id).with_for_update())
        if lease is None or lease.claim_token != item.token or lease.lease_until <= self.clock():
            return None
        job = await session.get(Job, item.job_id)
        if job.status is not JobStatus.RUNNING:
            return None
        return lease, job, await session.get(MarketingRun, item.run_id)

    async def reserve_creative_image(self, item):
        """Commit the paid-image boundary before calling the external provider."""
        async with self.sessions() as session, session.begin():
            active = await self._active(session, item)
            if active is None:
                raise WorkflowError("Image generation claim is no longer active.")
            lease, job, run = active
            if job.workflow_step != "creative" or _image_attempt_may_have_run(lease, job, run):
                raise WorkflowError("Image generation is already reserved or unavailable for this step.")
            run.state_json = {**(run.state_json or {}), "creative_image_job_id": job.job_id}

    def responses_hooks(self, item):
        async def before(fields):
            await self._record_responses_call(item, fields, finished=False)

        async def after(fields):
            await self._record_responses_call(item, fields, finished=True)

        return before, after

    async def _record_responses_call(self, item, fields, *, finished):
        async with self.sessions() as session, session.begin():
            active = await self._active(session, item)
            if active is None:
                raise WorkflowError("Responses claim is no longer active.")
            lease, job, run = active
            saved = _responses_checkpoint(job, run)
            call_id = fields["provider_call_id"]
            if finished:
                if saved.get("outcome") != "reserved" or saved.get("call_id") != call_id:
                    raise WorkflowError("Responses reservation is unavailable.")
                safe_retry = fields["request_not_sent"] or (
                    fields.get("http_status") == 429 and not fields.get("outcome_unknown", True)
                )
                outcome = "safe_retry" if safe_retry else "completed" if fields["outcome"] == "success" else "uncertain"
                if fields.get("http_status") == 429 and fields.get("retry_after") is not None:
                    available_at = retry_available_at(fields["retry_after"], now=self.clock(), attempts=lease.attempts,
                                                      remaining=provider_execution_remaining())
                    if available_at is None:
                        outcome = "retry_deadline"
                    else:
                        lease.available_at = max(lease.available_at, available_at)
                saved = {**saved, "outcome": outcome}
                if outcome == "safe_retry":
                    saved["retry_basis"] = "before_send" if fields["request_not_sent"] else "explicit_refusal"
            else:
                if saved.get("outcome") in {"reserved", "uncertain"}:
                    raise WorkflowError("An earlier Responses call is unresolved.")
                # Creative can issue both a structured result and an image brief
                # under a single claim. Preserve prior paid work for recovery.
                saved = {"job_id": job.job_id, "call_id": call_id, "outcome": "reserved",
                         "earlier_call_may_have_run": _responses_attempt_may_have_run(saved)}
            run.state_json = {**(run.state_json or {}), "fixed_responses": saved}

    def _deliveries(self, session, job_id, parts):
        for part, payload in enumerate(parts):
            session.add(WorkflowDelivery(job_id=job_id, part=part, payload_json=payload, available_at=self.clock()))

    @fenced_result_write
    async def finish(self, item, artifact, parts):
        async with self.sessions() as session, session.begin():
            await end_attempt(session, item.job_id, item.token)
            active = await self._active(session, item)
            if active is None:
                return False
            lease, job, run = active
            if run.workflow_type == WORKSPACE_IMAGE:
                await require_scope(session, run.user_id, run.input_json[SCOPE_KEY])
            session.add(MarketingArtifact(run_id=item.run_id, artifact_key=item.step,
                                           artifact_type=artifact["schema_version"], step=item.step, payload_json=artifact))
            await self.jobs.transition_job(session, job.job_id, job.version, JobStatus.SUCCEEDED,
                                           result_json={"artifact_key": item.step, "schema_version": artifact["schema_version"]})
            run.status = {"analysis": "awaiting_creative", "creative": "awaiting_mentor",
                          "mentor": "completed", "image": "completed"}[item.step]
            run.error, run.updated_at = None, self.clock().replace(tzinfo=None)
            lease.claim_token = lease.lease_until = None
            if run.workflow_type != WORKSPACE_IMAGE:
                self._deliveries(session, job.job_id, parts)
        return True

    async def _fail_locked(self, session, lease, job, run, message):
        await self.jobs.transition_job(session, job.job_id, job.version, JobStatus.FAILED, error=message)
        run.status, run.error = "failed", message
        run.updated_at = self.clock().replace(tzinfo=None)
        lease.claim_token = lease.lease_until = None
        if run.workflow_type != WORKSPACE_IMAGE:
            self._deliveries(session, job.job_id, [{"kind": "text", "text": f"Проект {run.run_id}: {message}"}])

    async def fail(self, item, *, retryable: bool, message: str):
        async with self.sessions() as session, session.begin():
            await end_attempt(session, item.job_id, item.token)
            active = await self._active(session, item)
            if active is None:
                return False
            lease, job, run = active
            if retryable and _image_attempt_may_have_run(lease, job, run):
                await self._fail_locked(session, lease, job, run, IMAGE_OUTCOME_UNKNOWN)
            elif _responses_checkpoint(job, run).get("outcome") == "retry_deadline":
                await self._fail_locked(session, lease, job, run, RESPONSES_RETRY_DEADLINE)
            elif retryable and _responses_attempt_may_have_run(_responses_checkpoint(job, run)):
                await self._fail_locked(session, lease, job, run, RESPONSES_OUTCOME_UNKNOWN)
            elif retryable and lease.attempts < 3:
                lease.claim_token = lease.lease_until = None
                lease.available_at = max(lease.available_at, retry_available_at(None, now=self.clock(), attempts=lease.attempts))
                run.status = "queued"
            else:
                await self._fail_locked(session, lease, job, run, message)
        return True
