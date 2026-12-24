"""Run with python -m app.worker. External work never owns a DB transaction."""
import asyncio
from contextlib import AsyncExitStack, nullcontext
from functools import partial
import logging
import signal

import httpx
from sqlalchemy.exc import SQLAlchemyError

from app.config import settings
from app.db import AsyncSessionLocal
from app.llm.openai_images import ImageGenerationOutcomeUnknown
from app.llm.telemetry import responses_receipts
from app.llm.provider_admission import check_provider_admission
from app.logging import setup_logging
from app.orchestration_runtime.composition import build_production_graph_runtime
from app.services import email_outbox
from app.services.telegram_brand_selection import SelectionUnavailable, selected_brand_provider
from app.services.workspace_execution import WorkspaceAccessChanged, workspace_provider
from app.workflows.executors import MarketingExecutors, InsufficientSource, InvalidModelOutput
from app.workflows.presentation import delivery_parts
from app.workflows.queue import RedisWakeups, FIXED_WAKEUP_KEY, GRAPH_WAKEUP_KEY
from app.workflows.service import IMAGE_OUTCOME_UNKNOWN, MarketingWorkflowService

log = logging.getLogger(__name__)


def transient_provider_failure(exc):
    """Existing provider adapters wrap exhausted retries in RuntimeError."""
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if isinstance(exc, (TimeoutError, httpx.TimeoutException, httpx.NetworkError)):
            return True
        if isinstance(exc, httpx.HTTPStatusError):
            return exc.response.status_code in {408, 429, 500, 502, 503, 504}
        exc = exc.__cause__
    return False


class MarketingWorker:
    def __init__(self, service, executors):
        self.service, self.executors = service, executors

    async def once(self, job_id=None):
        item = await self.service.claim(job_id)
        if item is None:
            return False
        try:
            boundary = selected_brand_provider(
                item.snapshot["telegram_id"], item.web_brand_reference, sessions=self.service.sessions,
            ) if getattr(item, "web_brand_reference", None) is not None else nullcontext()
            scope = getattr(item, "workspace_scope", None)
            if scope is not None:
                boundary = workspace_provider(self.service.sessions, scope["owner_id"], scope)
            with boundary:
                await check_provider_admission()
                async with asyncio.timeout(settings.WORKFLOW_TIMEOUT_SECONDS) as timeout:
                    before_image = partial(self.service.reserve_creative_image, item) if item.step == "creative" else None
                    with responses_receipts(self.service.responses_hooks(item), timeout):
                        artifact = await self.executors.execute(item, before_image=before_image)
            await self.service.finish(item, artifact, [] if scope is not None else delivery_parts(artifact))
        except (SelectionUnavailable, WorkspaceAccessChanged):
            await self.service.fail(item, retryable=False, message="web_brand_changed")
        except (InsufficientSource, InvalidModelOutput) as exc:
            await self.service.fail(item, retryable=False, message=str(exc))
        except ImageGenerationOutcomeUnknown:
            await self.service.fail(item, retryable=False, message=IMAGE_OUTCOME_UNKNOWN)
        except (TimeoutError, httpx.TimeoutException, httpx.NetworkError):
            await self.service.fail(item, retryable=True, message="Провайдер временно недоступен или не ответил вовремя. Создайте новый запрос.")
        except httpx.HTTPStatusError as exc:
            retryable = exc.response.status_code in {408, 429, 500, 502, 503, 504}
            await self.service.fail(item, retryable=retryable, message="Не удалось получить результат от провайдера. Проверьте настройки или создайте новый запрос.")
        except SQLAlchemyError:
            # Leave the lease recoverable when persistence is unavailable.
            raise
        except Exception as exc:
            # Do not persist provider responses, URLs containing credentials or tracebacks.
            log.error("Workflow attempt failed job_id=%s error_type=%s", item.job_id, type(exc).__name__)
            await self.service.fail(item, retryable=transient_provider_failure(exc),
                                    message="Не удалось завершить шаг. Обратитесь к администратору с ID проекта.")
        finally:
            # Provider contexts have unwound, including cancellation and stale
            # fencing. A failed cleanup retains the durable marker conservatively.
            try:
                await self.service.release_attempt(item)
            except Exception as exc:
                log.error("Attempt cleanup unavailable lane=fixed error_type=%s", type(exc).__name__)
        return True


class ScanInterval:
    """The single-slot Workspace lane needs only the PostgreSQL due scan."""
    async def wait(self):
        await asyncio.sleep(1)


async def run_lane(worker, queue, *, lane):
    """Every iteration scans PostgreSQL before consulting an expendable hint."""
    # Python 3.11 asyncio.wait_for (used by Redis socket writes) can return
    # a completed result while swallowing a simultaneous CancelledError. The
    # cancellation request remains set: never admit another scan or hinted job.
    task = asyncio.current_task()
    while not task.cancelling():
        try:
            if not await worker.once() and not task.cancelling():
                hint = await queue.wait()
                if hint and not task.cancelling():
                    await worker.once(hint)
        except Exception as exc:
            # Cancellation is BaseException: leave the active lease recoverable.
            log.error("Worker loop unavailable lane=%s error_type=%s", lane, type(exc).__name__)
            await asyncio.sleep(2)
    raise asyncio.CancelledError


async def main(*, sessions=AsyncSessionLocal, queue_factory=RedisWakeups,
               graph_factory=build_production_graph_runtime, fixed_executor_factory=MarketingExecutors):
    setup_logging()
    loop, task = asyncio.get_running_loop(), asyncio.current_task()
    # Docker sends SIGTERM. TaskGroup cancellation interrupts provider I/O and
    # closes per-call clients without recording a domain failure on shutdown.
    previous_sigterm = signal.getsignal(signal.SIGTERM)
    handles_sigterm = False
    try:
        try:
            loop.add_signal_handler(signal.SIGTERM, task.cancel)
            handles_sigterm = True
        except (NotImplementedError, RuntimeError):
            pass  # Windows/non-main-thread loops use normal task cancellation.
        async with AsyncExitStack() as resources:
            fixed_queue = queue_factory(key=FIXED_WAKEUP_KEY)
            resources.push_async_callback(fixed_queue.close)
            graph_queue = queue_factory(key=GRAPH_WAKEUP_KEY)
            resources.push_async_callback(graph_queue.close)
            service = MarketingWorkflowService(sessions, queue=fixed_queue)
            graph = graph_factory(sessions=sessions, queue=graph_queue, fixed_queue_key=fixed_queue.key)
            log.info("Worker lanes ready fixed=%s graph=%s registry=%s",
                     settings.WORKER_CONCURRENCY, settings.GRAPH_WORKER_CONCURRENCY, graph.metadata.version)
            async with asyncio.TaskGroup() as group:
                if settings.authenticated_dialogue_enabled():
                    from app.marketing_copilot.production import build_production_copilot_api
                    from app.services.workspace_queue import WorkspaceWorker
                    api = build_production_copilot_api(sessions=sessions, queue=graph_queue)
                    group.create_task(run_lane(WorkspaceWorker(sessions, api), ScanInterval(), lane="workspace"))
                if settings.WEB_API_ENABLED and settings.WEB_EMAIL_AUTH_ENABLED and email_outbox.configured():
                    email_queue = queue_factory(key=email_outbox.QUEUE_KEY)
                    resources.push_async_callback(email_queue.close)
                    group.create_task(run_lane(email_outbox.EmailWorker(sessions), email_queue, lane="email"))
                for index in range(settings.WORKER_CONCURRENCY):
                    group.create_task(run_lane(MarketingWorker(service, fixed_executor_factory()),
                                               fixed_queue, lane=f"fixed-{index}"))
                for index in range(settings.GRAPH_WORKER_CONCURRENCY):
                    group.create_task(run_lane(graph.create_worker(), graph_queue, lane=f"graph-{index}"))
    finally:
        if handles_sigterm:
            loop.remove_signal_handler(signal.SIGTERM)
            signal.signal(signal.SIGTERM, previous_sigterm)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
