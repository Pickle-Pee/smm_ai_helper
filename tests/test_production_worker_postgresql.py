"""Two production lane families on disposable PostgreSQL/Redis, fake providers."""
import asyncio
from datetime import datetime, timedelta, timezone
from functools import partial
import json
import logging
import os
import uuid

import httpx
import pytest
from redis.asyncio import Redis
from sqlalchemy import delete, select

from app.models import JobExecution, JobStatus, MarketingRun, User
from app.module_registry import ModuleId, ModuleRegistry
from app.orchestration_runtime.composition import build_production_graph_runtime
from app.worker import MarketingWorker, main
from app.workflows.executors import MarketingExecutors
from app.workflows.queue import RedisWakeups, FIXED_WAKEUP_KEY, GRAPH_WAKEUP_KEY
from app.workflows.service import MarketingWorkflowService
from tests.postgresql_support import mvp_database
from tests.test_graph_postgresql import Clock, cleanup, state
from tests.test_marketing_mvp_postgresql import request
from tests.test_module_executors import analyzer
from tests.test_strategy_builder import strategy_compiled, strategy_context, StrategyModel
from tests.workflow_fakes import FakeModel, FakeAnalyzer, FakeImages


def fixed_executors(model=None):
    return MarketingExecutors(model_call=model or FakeModel(), analyzer=FakeAnalyzer(), images=FakeImages())


async def seed(db, runtime, fixed_service):
    actor = int(uuid.uuid4().hex[:12], 16)
    fixed = await fixed_service.start(actor, request())
    async with db() as session:
        owner = await session.scalar(select(User.id).where(User.telegram_id == actor))
    rid = uuid.uuid4().hex
    plan = strategy_compiled(strategy_context(("https://competitor.example/",), market=True), runtime.executors)
    await runtime.service.start_compiled_run(owner_id=owner, run_id=rid, plan=plan)
    return actor, owner, fixed, rid


async def cleanup_pair(db, fixed, rid, owner):
    async with db() as session, session.begin():
        await session.execute(delete(MarketingRun).where(MarketingRun.run_id == fixed["run_id"]))
    await cleanup(db, rid, owner)


async def wait_until(check, timeout=20):
    async with asyncio.timeout(timeout):
        while not await check():
            await asyncio.sleep(.05)


@pytest.mark.parametrize("redis_mode", ["available", "lost", "unavailable"])
def test_main_composition_simultaneous_fixed_and_strategy(mvp_database, monkeypatch, redis_mode):
    if not os.getenv("REDIS_TEST_URL"):
        pytest.skip("REDIS_TEST_URL required for isolated production lane integration")
    async def exercise():
        clients, queues = [], []
        model = StrategyModel(use_parents=True)
        original = httpx.AsyncClient
        provider_calls = []
        async def respond(request):
            payload = json.loads(request.content)
            provider_calls.append(payload)
            fmt = payload["text"]["format"]
            expected = set(json.loads(payload["input"][1]["content"])["expected_outputs"])
            full_positioning = set(ModuleRegistry.load("1.3.0").get(ModuleId.POSITIONING).outputs)
            full_experiments = set(ModuleRegistry.load("1.3.0").get(ModuleId.EXPERIMENTS).outputs)
            assert fmt["strict"] is True
            assert payload["max_output_tokens"] == (
                16000 if expected in (full_positioning, full_experiments)
                or "main_growth_constraint" in expected else 4000)
            text = await model(instruction=payload["input"][0]["content"], text=payload["input"][1]["content"],
                               response_schema=fmt["schema"])
            return httpx.Response(200, json={"status": "completed", "output_text": text})
        def http_client(**kwargs):
            result = original(**kwargs, transport=httpx.MockTransport(respond))
            clients.append(result)
            return result
        from tests.mock_provider import isolate_wire_test
        isolate_wire_test(monkeypatch)
        monkeypatch.setattr(httpx, "AsyncClient", http_client)
        def queue_factory(*, key):
            url = "redis://127.0.0.1:1/15" if redis_mode == "unavailable" else os.environ["REDIS_TEST_URL"]
            result = RedisWakeups(Redis.from_url(url, decode_responses=True, socket_connect_timeout=.1,
                                                socket_timeout=2), key=key)
            queues.append(result)
            return result
        fixed_queue, graph_queue = queue_factory(key=FIXED_WAKEUP_KEY), queue_factory(key=GRAPH_WAKEUP_KEY)
        factory = partial(build_production_graph_runtime, analyzer=analyzer())
        runtime = factory(queue=graph_queue, sessions=mvp_database)
        fixed_service = MarketingWorkflowService(mvp_database, queue=fixed_queue)
        if redis_mode != "unavailable":
            await graph_queue.client.delete(FIXED_WAKEUP_KEY, GRAPH_WAKEUP_KEY)
        actor, owner, fixed, rid = await seed(mvp_database, runtime, fixed_service)
        process = None
        try:
            _, graph_jobs, _ = await state(mvp_database, rid)
            assert len(graph_jobs) == 2  # Initial market/competitor research persisted before execution.
            fixed_id = fixed["jobs"][0]["job_id"]
            graph_id = graph_jobs[0].job_id
            # PostgreSQL boundary, including explicitly wrong hints (no ID heuristics).
            assert not await MarketingWorker(fixed_service, fixed_executors()).once(graph_id)
            assert not await runtime.create_worker().once(fixed_id)
            async with mvp_database() as session:
                assert (await session.get(JobExecution, graph_id)).attempts == 0
                assert (await session.get(JobExecution, fixed_id)).attempts == 0
            if redis_mode != "unavailable":
                assert await fixed_queue.wait() == fixed_id
                assert {await graph_queue.wait(), await graph_queue.wait()} == {j.job_id for j in graph_jobs}
                # A wrong/stale Redis hint must be harmless even with a pending fixed Job.
                await graph_queue.wake(fixed_id)
                assert not await runtime.create_worker().once(await graph_queue.wait())
                await graph_queue.wake("unknown-stale-job")
                assert not await runtime.create_worker().once(await graph_queue.wait())
                if redis_mode == "available":
                    await fixed_queue.wake(fixed_id)
                    for job in graph_jobs:
                        await graph_queue.wake(job.job_id)
                # 'lost' intentionally has no hints left. Both lanes must scan DB.
            process = asyncio.create_task(main(sessions=mvp_database, queue_factory=queue_factory,
                graph_factory=factory, fixed_executor_factory=fixed_executors))
            async def complete():
                graph = (await state(mvp_database, rid))[0]
                fixed_status = await fixed_service.status(actor, fixed["run_id"])
                return graph.status == "completed" and fixed_status["status"] == "awaiting_creative"
            await wait_until(complete)
            assert not process.done()
            _, jobs, artifacts = await state(mvp_database, rid)
            assert len(jobs) == len(artifacts) == len(model.calls) == len(provider_calls) == 5
            assert [c["max_output_tokens"] for c in provider_calls].count(16000) == 3
            assert all(j.kind == "orchestration.module" and j.status is JobStatus.SUCCEEDED for j in jobs)
            fixed_run, fixed_jobs, _ = await state(mvp_database, fixed["run_id"])
            assert len(fixed_jobs) == 1 and fixed_jobs[0].kind == "marketing.step"
            assert fixed_jobs[0].status is JobStatus.SUCCEEDED
            assert all(c.is_closed for c in clients)
        finally:
            if process is not None:
                process.cancel()
                await asyncio.gather(process, return_exceptions=True)
            await cleanup_pair(mvp_database, fixed, rid, owner)
            if redis_mode != "unavailable":
                await graph_queue.client.delete(FIXED_WAKEUP_KEY, GRAPH_WAKEUP_KEY)
            for q in queues:
                await q.close()
    asyncio.run(exercise())


def test_shutdown_leaves_both_active_leases_recoverable(mvp_database):
    from tests.test_production_graph_worker import queue
    async def exercise():
        graph_started, fixed_started = asyncio.Event(), asyncio.Event()
        async def graph_model(**kwargs):
            graph_started.set()
            await asyncio.Event().wait()
        async def fixed_model(**kwargs):
            fixed_started.set()
            await asyncio.Event().wait()
        factory = partial(build_production_graph_runtime, model_call=graph_model, analyzer=analyzer())
        runtime = factory(sessions=mvp_database, queue=queue())
        fixed_service = MarketingWorkflowService(mvp_database)
        actor, owner, fixed, rid = await seed(mvp_database, runtime, fixed_service)
        # Only in-memory test queues here; PostgreSQL claims remain real.
        def queue_factory(*, key):
            result = queue(key)
            async def wait():
                await asyncio.Event().wait()
            result.wait = wait
            return result
        process = asyncio.create_task(main(sessions=mvp_database, queue_factory=queue_factory,
            graph_factory=factory, fixed_executor_factory=lambda: fixed_executors(fixed_model)))
        try:
            await asyncio.wait_for(asyncio.gather(graph_started.wait(), fixed_started.wait()), 10)
            process.cancel()
            with pytest.raises(asyncio.CancelledError):
                await process
            all_jobs = (await state(mvp_database, rid))[1] + (await state(mvp_database, fixed["run_id"]))[1]
            active = [j for j in all_jobs if j.status is JobStatus.RUNNING]
            assert {j.kind for j in active} == {"marketing.step", "orchestration.module"}
            assert all(j.status is not JobStatus.FAILED for j in all_jobs)
            async with mvp_database() as session, session.begin():
                for job in active:
                    lease = await session.get(JobExecution, job.job_id)
                    assert lease.attempts == 1 and lease.claim_token and lease.lease_until
                    lease.lease_until = datetime.now(timezone.utc) - timedelta(seconds=1)
            replacement = build_production_graph_runtime(sessions=mvp_database, queue=queue(),
                model_call=StrategyModel(use_parents=True), analyzer=analyzer())
            for job in active:
                worker = (replacement.create_worker() if job.kind == "orchestration.module"
                          else MarketingWorker(fixed_service, fixed_executors()))
                assert await worker.once(job.job_id)
            async with mvp_database() as session:
                for job in active:
                    lease = await session.get(JobExecution, job.job_id)
                    assert lease.attempts == 2 and lease.claim_token is None
        finally:
            process.cancel()
            await asyncio.gather(process, return_exceptions=True)
            await cleanup_pair(mvp_database, fixed, rid, owner)
    asyncio.run(exercise())


@pytest.mark.parametrize("status,body,attempts", [
    *((status, {"error": "SECRET"}, 3 if status == 429 else 1) for status in (408, 429, 500, 502, 503, 504)),
    *((status, {"error": "SECRET"}, 1) for status in (400, 401, 403)),
    ("timeout", {}, 1), ("transport", {}, 3), ("protocol", {}, 1),
    (200, "invalid JSON SECRET", 1), (200, {"output_text": "malformed SECRET"}, 1),
    (200, {"output_text": '{}'}, 1),
    (200, {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"},
           "output": [], "usage": {"output_tokens": 0,
           "output_tokens_details": {"reasoning_tokens": 0}}}, 1),
    (200, {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"},
           "output": [], "usage": {"output_tokens": 16000,
           "output_tokens_details": {"reasoning_tokens": 16000}}}, 1),
    (200, {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"},
           "output": [], "usage": {"output_tokens": 0}}, 1),
])
def test_production_transport_retry_budget_is_owned_only_by_job_execution(mvp_database, monkeypatch, caplog, status, body, attempts):
    from tests.test_graph_model_adapter import install_transport
    from tests.test_production_graph_worker import queue
    caplog.set_level(logging.INFO, logger="app.llm.openai_text")
    monkeypatch.setattr(logging.getLogger("app.llm.openai_text"), "disabled", False)
    async def exercise():
        calls = []
        def respond(request):
            calls.append(request)
            if status in {"timeout", "transport", "protocol"}:
                error = {"timeout": httpx.ReadTimeout, "transport": httpx.ConnectError,
                         "protocol": httpx.RemoteProtocolError}[status]
                raise error("SECRET", request=request)
            if isinstance(body, str):
                return httpx.Response(status, text=body)
            envelope = {**body, "id": f"resp_retry_{len(calls)}"} if isinstance(body, dict) and status != 429 else body
            return httpx.Response(status, json=envelope, headers={"x-request-id": f"req_retry_{len(calls)}"})
        clients = install_transport(monkeypatch, respond)
        runtime = build_production_graph_runtime(sessions=mvp_database, queue=queue(), analyzer=analyzer())
        clock = Clock()
        runtime.service.clock = clock
        rid = uuid.uuid4().hex
        async with mvp_database() as session, session.begin():
            owner = User(telegram_id=int(uuid.uuid4().hex[:12], 16))
            session.add(owner)
            await session.flush()
            owner_id = owner.id
        try:
            await runtime.service.start_compiled_run(owner_id=owner_id, run_id=rid,
                plan=strategy_compiled(executors=runtime.executors))
            worker = runtime.create_worker()
            for attempt in range(attempts):
                assert await worker.once()
                assert not await worker.once()  # No retry until durable available_at.
                if attempt < attempts - 1:
                    run, jobs, artifacts = await state(mvp_database, rid)
                    assert run.status == "queued" and jobs[0].status is JobStatus.RUNNING and not artifacts
                    async with mvp_database() as session:
                        lease = await session.get(JobExecution, jobs[0].job_id)
                        assert lease.available_at == clock() + timedelta(seconds=5 * 2 ** attempt)
                        assert lease.claim_token is None and lease.lease_until is None
                    clock.tick(5 * 2 ** attempt - 1)
                    assert not await worker.once()
                    clock.tick(1)
            assert not await worker.once()
            run, jobs, artifacts = await state(mvp_database, rid)
            assert run.status == "failed" and len(jobs) == 1 and not artifacts
            assert jobs[0].status is JobStatus.FAILED
            events = [r for r in caplog.records if getattr(r, "event", None) == "finished"
                      and getattr(r, "run_id", None) == rid]
            assert len(events) == attempts
            assert [r.graph_attempt for r in events] == list(range(1, attempts + 1))
            assert len({r.graph_attempt_id for r in events}) == attempts
            assert len({r.provider_call_id for r in events}) == attempts
            assert len({r.schema_fingerprint for r in events}) == 1
            assert all(r.job_id == jobs[0].job_id == r.module_execution_id for r in events)
            assert all(r.node_id == jobs[0].workflow_step and r.module_id == ModuleId.POSITIONING.value
                       and r.plan_revision == 1 for r in events)
            if isinstance(status, int) and not isinstance(body, str):
                assert [r.x_request_id for r in events] == [f"req_retry_{i}" for i in range(1, attempts + 1)]
                if status != 429:
                    assert [r.response_id for r in events] == [f"resp_retry_{i}" for i in range(1, attempts + 1)]
            assert len(calls) == attempts and all(c.is_closed for c in clients)
            assert len({request.content for request in calls}) == 1
            assert "SECRET" not in caplog.text
            assert "SECRET" not in str(run.state_json) + str(jobs[0].error)
            async with mvp_database() as session:
                lease = await session.get(JobExecution, jobs[0].job_id)
                assert lease.attempts == attempts
                assert lease.claim_token is None and lease.lease_until is None
        finally:
            await cleanup(mvp_database, rid, owner_id)
    asyncio.run(exercise())


def test_concurrent_successes_correlate_to_committed_graph_claims(mvp_database, monkeypatch, caplog):
    from app.llm.telemetry import correlation_fields
    from tests.test_graph_model_adapter import install_transport
    from tests.test_production_graph_worker import queue
    import hashlib

    caplog.set_level(logging.INFO, logger="app.llm.openai_text")
    monkeypatch.setattr(logging.getLogger("app.llm.openai_text"), "disabled", False)
    async def exercise():
        model = StrategyModel(use_parents=True)
        entered, barrier = [], asyncio.Event()
        async def respond(request):
            fields = correlation_fields()
            entered.append(fields)
            if len(entered) == 2:
                barrier.set()
            await asyncio.wait_for(barrier.wait(), 5)
            payload = json.loads(request.content)
            text = await model(instruction=payload["input"][0]["content"],
                text=payload["input"][1]["content"], response_schema=payload["text"]["format"]["schema"])
            return httpx.Response(200, json={"status": "completed", "output_text": text,
                "id": "resp_" + fields["run_id"], "usage": {"input_tokens": 4, "output_tokens": 7,
                "total_tokens": 11, "output_tokens_details": {"reasoning_tokens": 0}}},
                headers={"x-request-id": "req_" + fields["run_id"]})
        clients = install_transport(monkeypatch, respond)
        runtime = build_production_graph_runtime(sessions=mvp_database, queue=queue(), analyzer=analyzer())
        run_ids = [uuid.uuid4().hex for _ in range(2)]
        async with mvp_database() as session, session.begin():
            owner = User(telegram_id=int(uuid.uuid4().hex[:12], 16))
            session.add(owner)
            await session.flush()
            owner_id = owner.id
        claims = []
        original_claim = runtime.service.claim
        async def claim(job_id=None):
            item = await original_claim(job_id)
            if item is not None:
                claims.append(item)
            return item
        monkeypatch.setattr(runtime.service, "claim", claim)
        try:
            jobs = []
            for rid in run_ids:
                await runtime.service.start_compiled_run(owner_id=owner_id, run_id=rid,
                    plan=strategy_compiled(executors=runtime.executors))
                jobs.append((await state(mvp_database, rid))[1][0].job_id)
            assert all(await asyncio.gather(*(runtime.create_worker().once(job) for job in jobs)))
            finished = [r for r in caplog.records if getattr(r, "event", None) == "finished"
                        and getattr(r, "run_id", None) in run_ids]
            assert len(entered) == len(finished) == len(claims) == 2
            assert len({r.provider_call_id for r in finished}) == 2
            for item in claims:
                record = next(r for r in finished if r.job_id == item.job_id)
                assert record.outcome == "success" and record.response_status == "completed"
                assert record.run_id == item.run_id and record.module_execution_id == item.job_id
                assert record.graph_attempt == item.attempt == 1
                assert record.graph_attempt_id == hashlib.sha256(item.claim_token.encode()).hexdigest()
                assert record.response_id == "resp_" + item.run_id and record.x_request_id == "req_" + item.run_id
                assert record.input_tokens == 4 and record.output_tokens == 7 and record.total_tokens == 11
                assert item.claim_token not in caplog.text
                async with mvp_database() as session:
                    lease = await session.get(JobExecution, item.job_id)
                    assert lease.attempts == record.graph_attempt and lease.claim_token is None
                _, persisted_jobs, artifacts = await state(mvp_database, item.run_id)
                assert next(j for j in persisted_jobs if j.job_id == item.job_id).status is JobStatus.SUCCEEDED
                assert len(artifacts) == 1
            assert correlation_fields() == {"correlation_state": "unbound"}
            assert all(c.is_closed for c in clients)
        finally:
            async with mvp_database() as session, session.begin():
                await session.execute(delete(MarketingRun).where(MarketingRun.run_id.in_(run_ids)))
                await session.execute(delete(User).where(User.id == owner_id))
    asyncio.run(exercise())
