"""Only disposable PostgreSQL and an in-process synthetic HTTP provider."""
import asyncio
import base64
import json
import os
import signal
import subprocess
import sys
from unittest.mock import AsyncMock

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import delete, text
from sqlalchemy.exc import OperationalError, SQLAlchemyError

from app.config import settings
from app.models import MarketingRun
from app.orchestration_runtime import checkpoints
from app.orchestration_runtime.contracts import module_job_id
from app.orchestration_runtime.model_adapter import production_model_call
from app.orchestration_runtime.worker import ModuleGraphWorker
from tests.postgresql_support import mvp_database
from tests.test_graph_model_adapter import install_transport
from tests.test_graph_postgresql import cleanup, notices, setup, state
from tests.test_module_executors import FakeModel
from tests.test_responses_governance_postgresql import fault, restarted


@pytest.fixture
def ring(monkeypatch):
    keys = {k: base64.b64encode(os.urandom(32)).decode() for k in ("v1", "v2")}
    monkeypatch.setattr(settings, "GRAPH_CHECKPOINT_ENABLED", True)
    monkeypatch.setattr(settings, "GRAPH_CHECKPOINT_ACTIVE_KEY", "v1")
    monkeypatch.setattr(settings, "GRAPH_CHECKPOINT_KEYS", SecretStr(json.dumps(keys)))
    return keys


def transport(monkeypatch, mode):
    calls = []
    model = FakeModel(use_parents=True)

    async def respond(request):
        calls.append(1)
        if mode.startswith("signal"):
            print("synthetic-post", flush=True)
        if mode == "signal_before":
            os.kill(os.getpid(), signal.SIGTERM)
        payload = json.loads(request.content)
        output = await model(text=payload["input"][1]["content"], response_schema=payload["text"]["format"]["schema"])
        if mode == "invalid":
            output = "{}"
        return httpx.Response(200, json={"status": "completed", "output_text": output,
                                       "usage": {"input_tokens": 23, "output_tokens": 19}})

    install_transport(monkeypatch, respond)
    return calls


async def saved(db, jid):
    async with db() as session:
        return await session.get(checkpoints.Checkpoint, jid)


async def outcome(db, rid, accepted):
    from app.marketing_copilot.api_errors import CopilotAPIError
    from app.marketing_copilot.run_reader import GraphRunReader
    from app.orchestration_runtime.service import GraphExecutionService
    from tests.graph_fakes import registry
    reader = GraphRunReader(db, GraphExecutionService(db, executors=registry(production_model_call)))
    run = (await state(db, rid))[0]
    first = await reader.get_for_owner(run.user_id, rid)
    assert first == await reader.get_for_owner(run.user_id, rid)
    assert bool(first.failure) != accepted
    with pytest.raises(CopilotAPIError):
        await reader.get_for_owner(-1, rid)
    for _ in range(2):
        run, _, artifacts = await state(db, rid)
        assert len(artifacts) == int(accepted)
        assert len(await notices(db, rid)) <= 1
        assert len(run.input_json["responses_retry"]["calls"]) == 1


@pytest.mark.parametrize("mode", [
    "restart", "race", "rotate", "remove_key", "corrupt", "version", "expire", "missing", "changed",
    "commit_ack", "artifact_ack", "sql", "invalid", "no_key", "no_table", "erase", "disabled", "redis", "ttl",
])
def test_checkpoint(mvp_database, monkeypatch, ring, mode):
    db = mvp_database
    calls = transport(monkeypatch, mode)

    async def exercise():
        service, clock, rid, owner = await setup(db, production_model_call, responses_governance=True)
        jid = module_job_id(rid, 1, "competitor_analysis")
        if mode == "ttl":
            monkeypatch.setattr(settings, "GRAPH_CHECKPOINT_TTL_SECONDS", 1)
        worker = ModuleGraphWorker(service)
        try:
            if mode in ("no_key", "no_table"):
                if mode == "no_key":
                    monkeypatch.setattr(settings, "GRAPH_CHECKPOINT_KEYS", SecretStr(""))
                    await worker.once(jid)
                else:
                    async def unavailable(session):
                        await session.execute(text("SELECT * FROM missing_graph_response_store"))
                    monkeypatch.setattr(checkpoints, "ready", unavailable)
                    with pytest.raises(SQLAlchemyError):
                        await worker.once(jid)
                assert not calls
                return
            if mode == "sql":
                async with fault(db, rid, "receipt", "commit"):
                    with pytest.raises(SQLAlchemyError):
                        await worker.once(jid)
                assert await saved(db, jid) is None
            elif mode in ("commit_ack", "artifact_ack"):
                method = "_provider_receipt" if mode == "commit_ack" else "_commit_result"
                original = getattr(service, method).__wrapped__ if mode == "artifact_ack" else service._provider_receipt
                lost = False

                async def disconnect(*args, **kwargs):
                    nonlocal lost
                    result = await original(*args, **kwargs)
                    if not lost and kwargs.get("finished", True):
                        lost = True
                        raise OperationalError(None, None, Exception("lost ACK"))
                    return result

                if mode == "artifact_ack":
                    from app.services.result_commit import fenced_result_write
                    monkeypatch.setattr(type(service), method, fenced_result_write(disconnect))
                else:
                    monkeypatch.setattr(service, method, disconnect)
                await worker.once(jid)
                assert lost and await saved(db, jid) is None
            elif mode == "invalid":
                await worker.once(jid)
                assert await saved(db, jid) is not None
            else:
                monkeypatch.setattr(service, "finish", AsyncMock(side_effect=asyncio.CancelledError))
                with pytest.raises(asyncio.CancelledError):
                    await worker.once(jid)
                row = await saved(db, jid)
                assert row.key_id == "v1" and b"outputs" not in row.ciphertext
                receipt = (await state(db, rid))[0].input_json["responses_retry"]["calls"][0]
                assert receipt["outcome"] == "success" and receipt["input_tokens"] == 23
                async with db() as session, session.begin():
                    row = await session.get(checkpoints.Checkpoint, jid)
                    if mode == "corrupt":
                        row.ciphertext = bytes(len(row.ciphertext))
                    if mode == "version":
                        row.codec = 2
                    if mode == "changed":
                        run = await session.get(MarketingRun, rid)
                        data = dict(run.input_json)
                        data["responses_retry"]["calls"][0]["input_tokens"] = 0
                        from sqlalchemy.orm.attributes import flag_modified
                        run.input_json = data
                        flag_modified(run, "input_json")
                    if mode == "missing":
                        await session.delete(row)
                    if mode == "expire":
                        await session.execute(text("UPDATE graph_response_checkpoints SET created_at=now()-interval '2 hours', "
                                                   "expires_at=now()-interval '1 second' WHERE job_id=:id"), {"id": jid})
                    if mode == "erase":
                        await session.execute(delete(MarketingRun).where(MarketingRun.run_id == rid))
                if mode == "erase":
                    assert await saved(db, jid) is None
                    return
                if mode == "ttl":
                    assert (row.expires_at - row.created_at).total_seconds() == 1
                    async with db() as session:
                        await session.execute(text("SELECT pg_sleep(1.01)"))
                if mode == "expire":
                    await checkpoints.purge(db)
                    assert await saved(db, jid) is None
                if mode in ("rotate", "remove_key"):
                    monkeypatch.setattr(settings, "GRAPH_CHECKPOINT_ACTIVE_KEY", "v2")
                    if mode == "remove_key":
                        monkeypatch.setattr(settings, "GRAPH_CHECKPOINT_KEYS", SecretStr(json.dumps({"v2": ring["v2"]})))
                if mode == "disabled":
                    monkeypatch.setattr(settings, "GRAPH_CHECKPOINT_ENABLED", False)
            clock.tick()
            workers = [restarted(db, service, clock) for _ in range(2)]
            if mode == "redis":
                from redis.asyncio import Redis
                from app.workflows.queue import RedisWakeups
                queue = RedisWakeups(Redis(host="127.0.0.1", port=1))
                for replacement in workers:
                    replacement.queue = queue
            retries = [ModuleGraphWorker(replacement).once(jid) for replacement in workers]
            assert sum(await asyncio.gather(*retries)) <= 1
            if mode == "disabled":
                assert (await state(db, rid))[0].status == "running"
                assert await saved(db, jid) is not None
                monkeypatch.setattr(settings, "GRAPH_CHECKPOINT_ENABLED", True)
                assert await ModuleGraphWorker(restarted(db, service, clock)).once(jid)
            accepted = mode in ("disabled", "redis", "rotate", "race", "restart", "commit_ack", "artifact_ack")
            await outcome(db, rid, accepted)
            if mode == "redis":
                await queue.client.aclose()
            if accepted:
                assert await saved(db, jid) is None
            assert calls == [1]
        finally:
            await cleanup(db, rid, owner)

    asyncio.run(exercise())


async def crash_child(jid, mode):
    from app.db import AsyncSessionLocal
    from app.orchestration_runtime.service import GraphExecutionService
    from tests.graph_fakes import registry

    service = GraphExecutionService(AsyncSessionLocal, executors=registry(production_model_call))
    patch = pytest.MonkeyPatch()
    transport(patch, mode)
    if mode == "signal_response":
        from app.llm import openai_text
        original = openai_text._single_attempt_output

        def stop(data):
            value = original(data)
            os.kill(os.getpid(), signal.SIGTERM)
            return value
        patch.setattr(openai_text, "_single_attempt_output", stop)
    elif mode == "signal_before_commit":
        store = checkpoints.store

        async def kill(session, *args):
            await store(session, *args)
            await session.flush()
            os.kill(os.getpid(), signal.SIGKILL)
        patch.setattr(checkpoints, "store", kill)
    elif mode == "signal_after_commit":
        original_receipt = service._provider_receipt

        async def kill(*args, **kwargs):
            await original_receipt(*args, **kwargs)
            if kwargs.get("finished"):
                os.kill(os.getpid(), signal.SIGKILL)
        patch.setattr(service, "_provider_receipt", kill)
    elif mode in ("signal_validated", "signal_artifact"):
        finish = service.finish

        async def kill(*args):
            if mode == "signal_artifact":
                assert await finish(*args)
            os.kill(os.getpid(), signal.SIGKILL)
        patch.setattr(service, "finish", kill)
    await ModuleGraphWorker(service).once(jid)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux worker process crash")
@pytest.mark.parametrize("cut", ["before", "response", "before_commit", "after_commit", "validated", "artifact"])
def test_worker_death(mvp_database, monkeypatch, ring, cut):
    async def exercise():
        db = mvp_database
        service, clock, rid, owner = await setup(db, production_model_call, responses_governance=True)
        jid = module_job_id(rid, 1, "competitor_analysis")
        try:
            child = await asyncio.create_subprocess_exec(
                sys.executable, "-c",
                "from tests.test_graph_response_checkpoints import crash_child,asyncio,sys; "
                "asyncio.run(crash_child(*sys.argv[1:]))", jid, "signal_" + cut,
                env={**os.environ, "DATABASE_URL": os.environ["MVP_TEST_DATABASE_URL"],
                     "GRAPH_CHECKPOINT_ENABLED": "true", "GRAPH_CHECKPOINT_ACTIVE_KEY": "v1",
                     "GRAPH_CHECKPOINT_KEYS": json.dumps(ring)}, stdout=subprocess.PIPE,
            )
            stdout, _ = await asyncio.wait_for(child.communicate(), timeout=45)
            assert child.returncode == (-signal.SIGTERM if cut in ("before", "response") else -signal.SIGKILL)
            assert stdout.count(b"synthetic-post") == 1
            assert bool(await saved(db, jid)) == (cut in ("after_commit", "validated"))
            clock.tick(900)
            calls = transport(monkeypatch, "restart")
            await ModuleGraphWorker(service).once(jid)
            await outcome(db, rid, cut in ("after_commit", "validated", "artifact"))
            assert not calls and await saved(db, jid) is None
        finally:
            await cleanup(db, rid, owner)

    asyncio.run(exercise())


@pytest.mark.parametrize("mode", ["settled", "lost", "revoked"])
def test_accounting_order_and_revocation(mvp_database, monkeypatch, ring, mode):
    from app.llm import monetary_guard
    from app.models import ProviderSpendBudget
    from app.services.workspace_execution import WorkspaceAccessChanged
    from tests.test_provider_spend_postgresql import set_envelope

    db = mvp_database
    monkeypatch.setattr(monetary_guard, "AsyncSessionLocal", db)
    monkeypatch.setattr(settings, "PROVIDER_SPEND_GUARD_ENABLED", True)
    monkeypatch.setattr(settings, "PROVIDER_TEXT_RATES_MICROUSD_PER_MILLION",
                        {settings.DEFAULT_TEXT_MODEL_HARD: (1000000, 1000000)})
    calls = transport(monkeypatch, "accepted")

    async def exercise():
        await set_envelope(db, 1000000)
        service, clock, rid, owner = await setup(db, production_model_call, responses_governance=True)
        jid = module_job_id(rid, 1, "competitor_analysis")
        original = monetary_guard._settle
        settlements = []

        async def observe(*args, **kwargs):
            assert await saved(db, jid) is not None
            settlements.append(1)
            if mode == "lost":
                raise asyncio.CancelledError
            return await original(*args, **kwargs)

        monkeypatch.setattr(monetary_guard, "_settle", observe)
        monkeypatch.setattr(service, "finish", AsyncMock(side_effect=asyncio.CancelledError))
        try:
            with pytest.raises(asyncio.CancelledError):
                await ModuleGraphWorker(service).once(jid)
            if mode == "revoked":
                monkeypatch.setattr(checkpoints, "authorize", AsyncMock(side_effect=WorkspaceAccessChanged))
            clock.tick()
            await ModuleGraphWorker(restarted(db, service, clock)).once(jid)
            await outcome(db, rid, mode == "settled")
            assert calls == settlements == [1]
            async with db() as session:
                budget = await session.get(ProviderSpendBudget, 1)
                assert budget.charged_microusd == (0 if mode == "lost" else 42)
                assert bool(budget.held_microusd) == (mode == "lost")
        finally:
            await cleanup(db, rid, owner)
            await set_envelope(db, 0)
    asyncio.run(exercise())


@pytest.mark.parametrize("mode", ["authorized", "revoked", "usage_mismatch"])
def test_restart_checks_workspace_and_usage(mvp_database, monkeypatch, ring, mode):
    from uuid import uuid4
    from sqlalchemy import func, update
    from app.models import (Membership, Organization, Project, ProjectBrand, WorkspaceMessage,
                            WorkspaceProviderUsage, WorkspaceThread)
    from app.services.workspace_execution import SCOPE_KEY, build_execution_context

    db = mvp_database
    monkeypatch.setattr(settings, "WEB_USAGE_ENABLED", True)
    calls = transport(monkeypatch, mode)

    async def exercise():
        service, clock, rid, uid = await setup(db, production_model_call, responses_governance=True)
        jid = module_job_id(rid, 1, "competitor_analysis")
        org, project, thread, message = (uuid4() for _ in range(4))
        try:
            async with db.begin() as session:
                session.add(Organization(id=org, name="Test", kind="team"))
                await session.flush()
                session.add(Membership(org_id=org, user_id=uid, role="editor"))
                session.add(Project(id=project, name="Test", org_id=org, created_by=uid))
                await session.flush()
                session.add(ProjectBrand(project_id=project, org_id=org, brand_name="Test"))
                session.add(WorkspaceThread(id=thread, org_id=org, project_id=project, created_by=uid, kind="copilot"))
                await session.flush()
                session.add(WorkspaceMessage(id=message, thread_id=thread, author_id=uid, seq=1, revision=1,
                                             request_key="w-" + str(uuid4()), input_json={"message": "Test"}))
                await session.flush()
                context = await build_execution_context(session, uid, message)
                run = await session.get(MarketingRun, rid)
                run.input_json = {**run.input_json, SCOPE_KEY: context.scope.model_dump(mode="json")}
            monkeypatch.setattr(service, "finish", AsyncMock(side_effect=asyncio.CancelledError))
            with pytest.raises(asyncio.CancelledError):
                await ModuleGraphWorker(service).once(jid)
            row = await saved(db, jid)
            async with db.begin() as session:
                usage = await session.get(WorkspaceProviderUsage, row.call_id)
                assert usage.state == "success"
                if mode == "revoked":
                    await session.execute(update(Membership).where(Membership.org_id == org).values(revoked_at=func.now()))
                if mode == "usage_mismatch":
                    usage.output_tokens += 1
            clock.tick()
            await ModuleGraphWorker(restarted(db, service, clock)).once(jid)
            await outcome(db, rid, mode == "authorized")
            assert calls == [1]
        finally:
            async with db.begin() as session:
                await session.execute(delete(Organization).where(Organization.id == org))
            await cleanup(db, rid, uid)
    asyncio.run(exercise())


def test_legacy_lease_fence_and_unprotected_work(mvp_database, monkeypatch, ring):
    from sqlalchemy.exc import DBAPIError

    async def exercise():
        db = mvp_database
        _, _, rid, owner = await setup(db, responses_governance=True)
        jid = module_job_id(rid, 1, "competitor_analysis")
        monkeypatch.setattr(settings, "GRAPH_CHECKPOINT_ENABLED", False)
        service, clock, ordinary, other = await setup(db)
        try:
            with pytest.raises(DBAPIError, match="graph checkpoint reader required"):
                async with db.begin() as session:
                    await session.execute(text("UPDATE job_executions SET claim_token='legacy', "
                        "lease_until=now() WHERE job_id=:id"), {"id": jid})
            assert await service.claim(jid) is None
            # Untargeted polling must still find a later unprotected graph.
            item = await service.claim()
            assert item.run_id == ordinary
            monkeypatch.setattr(settings, "GRAPH_CHECKPOINT_ENABLED", True)
            assert (await service.claim(jid)).attempt == 1
        finally:
            await cleanup(db, rid, owner)
            await cleanup(db, ordinary, other)
    asyncio.run(exercise())
