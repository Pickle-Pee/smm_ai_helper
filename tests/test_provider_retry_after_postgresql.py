"""TG-14-020: provider scheduling, restart and fencing with real PostgreSQL."""
import asyncio
from datetime import timedelta
from email.utils import format_datetime

import httpx
import pytest

from app.llm.openai_text import chat
from app.models import JobExecution, MarketingRun, User
from app.orchestration_runtime.contracts import module_job_id
from app.orchestration_runtime.model_adapter import production_model_call
from app.orchestration_runtime.service import GraphExecutionService
from app.orchestration_runtime.worker import ModuleGraphWorker
from app.worker import MarketingWorker
from app.workflows.executors import MarketingExecutors
from app.workflows.service import MarketingWorkflowService
from tests.postgresql_support import mvp_database
from tests.test_graph_model_adapter import install_transport
from tests.test_graph_postgresql import Clock, cleanup, setup
from tests.test_marketing_mvp_postgresql import actor_id, request
from tests.workflow_fakes import FakeAnalyzer
from sqlalchemy import select


@pytest.mark.parametrize("lane", ["graph", "fixed"])
@pytest.mark.parametrize(("header", "expected"), [
    (None, 5), ("2", 5), ("17", 17), ("date", 20), ("expired", 5),
    ("invalid", 5), ("-1", 5), ("9" * 100, None), ("901", None),
])
def test_provider_retry_schedule(mvp_database, monkeypatch, lane, header, expected):
    async def exercise():
        if lane == "graph":
            graph, clock, run_id, owner = await setup(
                mvp_database, model=production_model_call, responses_governance=True,
            )
            job_id = module_job_id(run_id, 1, "competitor_analysis")

            def worker():
                return ModuleGraphWorker(GraphExecutionService(
                    mvp_database, executors=graph.executors, clock=clock, responses_governance=True,
                ))
        else:
            clock = Clock()
            actor = actor_id()
            fixed = MarketingWorkflowService(mvp_database, clock=clock)
            accepted = await fixed.start(actor, request())
            run_id, job_id = accepted["run_id"], accepted["jobs"][0]["job_id"]
            async with mvp_database() as session:
                owner = await session.scalar(select(User.id).where(User.telegram_id == actor))

            def worker():
                return MarketingWorker(
                    MarketingWorkflowService(mvp_database, clock=clock),
                    MarketingExecutors(model_call=chat, analyzer=FakeAnalyzer()),
                )
        posts = []

        def provider(req):
            posts.append(req.method)
            value = header
            if header in ("date", "expired"):
                offset = 20 if header == "date" else -20
                value = format_datetime((clock() + timedelta(seconds=offset)).replace(microsecond=0), usegmt=True)
            return httpx.Response(429, headers={} if value is None else {"Retry-After": value})

        install_transport(monkeypatch, provider)
        try:
            assert await worker().once(job_id)
            assert posts == ["POST"]

            async def persisted():
                async with mvp_database() as session:
                    return await session.get(MarketingRun, run_id), await session.get(JobExecution, job_id)

            run, lease = await persisted()
            if expected is None:
                assert run.status == "failed"
                clock.tick(900)
                assert not await worker().once(job_id)
                assert posts == ["POST"]
                return
            assert run.status == "queued"
            expected_at = clock() + timedelta(seconds=expected)
            if header == "date":
                expected_at = expected_at.replace(microsecond=0)
            assert lease.available_at == expected_at

            # A PostgreSQL due scan and an early Redis job-ID hint share the same gate.
            clock.now = expected_at - timedelta(microseconds=1)
            assert not await worker().once()
            assert not await worker().once(job_id)
            assert posts == ["POST"]

            clock.now = expected_at
            results = await asyncio.gather(worker().once(job_id), worker().once(job_id))
            assert sorted(results) == [False, True]
            run, lease = await persisted()
            assert run.status == "queued" and lease.attempts == 2
            assert lease.available_at >= clock() + timedelta(seconds=10)
            assert posts == ["POST", "POST"]

            clock.now = lease.available_at
            assert await worker().once(job_id)
            run, lease = await persisted()
            assert run.status == "failed" and lease.attempts == 3
            clock.tick(900)
            assert not await worker().once(job_id)
            assert posts == ["POST", "POST", "POST"]
        finally:
            await cleanup(mvp_database, run_id, owner)

    asyncio.run(exercise())
