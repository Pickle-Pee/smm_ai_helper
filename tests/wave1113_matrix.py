"""Opt-in real-time ASGI queue matrix. Run python -m tests.wave1113_matrix [20 120].

Requires a clean checkout, Docker and cached postgres:15 and redis:7-alpine.
Each cell uses its own database, Redis namespace, process and disposable journal.
The process has no provider credentials and rejects non-loopback connections.
"""
import asyncio
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
from time import monotonic, sleep
from uuid import uuid4

import httpx
from sqlalchemy import select

from tests import wave1112_acceptance as fixture


CELLS = [(n, delay) for delay in (120, 60, 30, 15, 10, 5, 1) for n in (20, 10, 5, 2)]


@contextmanager
def stores():
    password = secrets.token_urlsafe(32)
    owned = []

    def store(port, *args):
        cid = subprocess.check_output(
            ["docker", "run", "--pull", "never", "--rm", "-d", "-p", f"127.0.0.1::{port}", *args],
            env=dict(os.environ, POSTGRES_PASSWORD=password), text=True,
        ).strip()
        owned.append(cid)
        return int(subprocess.check_output(["docker", "port", cid, str(port)], text=True).split(":")[-1])

    try:
        pg = store(5432, "--tmpfs", "/var/lib/postgresql/data", "-e", "POSTGRES_PASSWORD",
                   "postgres:15", "-c", "max_connections=150")
        redis = store(6379, "redis:7-alpine", "redis-server", "--databases", "32")
        for _ in range(60):
            if not subprocess.call(["docker", "exec", owned[0], "pg_isready", "-h", "127.0.0.1", "-U", "postgres"],
                                   stdout=subprocess.DEVNULL):
                break
            sleep(.5)
        else:
            raise RuntimeError("Disposable database did not start")
        yield owned[0], pg, redis, password
    finally:
        for cid in owned:
            subprocess.run(["docker", "stop", "-t", "1", cid], stdout=subprocess.DEVNULL, check=True)


def run_cell(cell, container, pg, redis, password):
    count, delay = cell
    index = CELLS.index(cell)
    name = f"smm_mvp_test_matrix_{index}"
    subprocess.run(["docker", "exec", container, "createdb", "-U", "postgres", name], check=True)
    env = {k: v for k, v in os.environ.items() if k.upper() in {
        "SYSTEMROOT", "PATH", "HOME", "TEMP", "TMP", "WINDIR", "USERPROFILE", "LANG"}}
    private = {field: secrets.token_urlsafe(32) for field in (
        "OPENAI_API_KEY", "BOT_BACKEND_TOKEN", "BOT_DELIVERY_TOKEN", "BOT_IDENTITY_TOKEN",
        "TELEGRAM_BOT_TOKEN", "WEB_CSRF_SECRET", "WEB_AUTH_RATE_LIMIT_SECRET",
        "WEB_EMAIL_OUTBOX_KEY", "ACCOUNT_PASSWORD")}
    with tempfile.TemporaryDirectory() as root:
        child = subprocess.run(
            [sys.executable, "-X", "utf8", "-m", "tests.wave1113_matrix", "--child"],
            env={**env, **private, "DATABASE_URL": f"postgresql+asyncpg://postgres:{password}@127.0.0.1:{pg}/{name}",
                 "REDIS_URL": f"redis://127.0.0.1:{redis}/{index}", "IMAGE_STORAGE_PATH": root + "/images"},
            input=json.dumps([root, count, delay]), capture_output=True, encoding="utf-8", timeout=delay + 240,
        )
        logs = child.stdout + child.stderr
        if any(secret in logs for secret in (*private.values(), password)):
            raise RuntimeError(f"Sensitive output in cell {cell}")
        if child.returncode:
            raise RuntimeError(f"Cell {cell} failed\n" + "\n".join(logs.splitlines()[-18:]))
        return next(line for line in child.stdout.splitlines() if line.startswith("matrix "))


def configure(root, count):
    from alembic import command
    from alembic.config import Config

    sys.addaudithook(fixture.audit)
    assert os.environ["DATABASE_URL"].endswith(tuple(f"/smm_mvp_test_matrix_{i}" for i in range(len(CELLS))))
    assert "@127.0.0.1:" in os.environ["DATABASE_URL"]
    os.environ.update(
        DEPLOYMENT_ENV="production", WEB_APP_ORIGIN=fixture.ORIGIN, COPILOT_EXPERIMENTS_ENABLED="false",
        BOT_SCOPED_AUTH_REQUIRED="true", PROVIDER_SPEND_GUARD_ENABLED="true",
        PROVIDER_TEXT_RATES_MICROUSD_PER_MILLION='{"gpt-6-luna":[1000000,1000000]}',
    )
    for feature in ("API", "WORKSPACE", "WORKSPACE_AUTHENTICATED_DIALOGUE", "DOCUMENTS", "EMAIL_AUTH",
                    "ACCOUNT_LINKING", "SHARED_HISTORY", "SHARED_HISTORY_WRITES", "USAGE"):
        os.environ[f"WEB_{feature}_ENABLED"] = "true"
    from app.config import settings
    from app.llm import spend_journal as journal

    assert settings.authenticated_dialogue_enabled()
    command.upgrade(Config("alembic.ini"), "head")
    text = ["text", settings.DEFAULT_TEXT_MODEL_HARD, 1, 1_000_000]
    stages = {s: text for s in ("intent", "answer", "qc")}
    fixture.AUTH = journal.provision(Path(root) / "authority", {
        "series": journal.digest(uuid4().hex), "pricing": journal.pricing(),
        "total": [3 * count, 0, 3_000_000 * count],
        "policies": {"workspace": {"limit": [3, 0, 3_000_000], "stages": stages}},
    })
    settings.PROVIDER_JOURNAL_PATH = fixture.AUTH.path
    settings.PROVIDER_JOURNAL_PIN = fixture.AUTH.pin
    settings.PROVIDER_RECOVERY_EPOCH = fixture.AUTH.epoch


async def exercise(count, delay):
    from app.db import AsyncSessionLocal
    from app.llm import spend_journal as journal
    from app.main import app
    from app.marketing_copilot.execution_store import WORKSPACE_RECEIPT
    from app.models import (Job, JobExecution, JobStatus, MarketingRun, ProviderSpendBudget,
                            ProviderSpendReservation, WorkspaceMessage, WorkspaceProviderUsage, WorkspaceResultSnapshot)
    from app.services.workspace_queue import WorkspaceWorker
    from tests.test_web_session_http import client

    async with AsyncSessionLocal.begin() as db:
        budget = await db.get(ProviderSpendBudget, 1)
        assert not budget.limit_microusd and not budget.charged_microusd and not budget.held_microusd
        budget.limit_microusd = count * 3_000_000
        budget.blocked = False

    entered = asyncio.Event()
    dispatched, finished, submitted, accepted = {}, {}, {}, {}
    active = peak = 0

    async def transport(self, request):
        nonlocal active, peak
        start = monotonic()
        active += 1
        peak = max(active, peak)
        try:
            response = await fixture.adapter(self, request)
            call = fixture.POSTS[-1]
            assert call not in dispatched
            dispatched[call] = start
            if len(dispatched) == 1:
                entered.set()
                await asyncio.sleep(delay)
            return response
        finally:
            active -= 1

    httpx.AsyncHTTPTransport.handle_async_request = transport
    async with app.router.lifespan_context(app):
        worker = WorkspaceWorker(AsyncSessionLocal, app.state.copilot_api)
        owners = []
        for i in range(count):
            browser = client()
            name = f"Owner{i}"
            project = await fixture.account(browser, name, True)
            thread = await fixture.thread_path(browser, project)
            owners.append((browser, name, thread, fixture.key()))

        async def submit(owner):
            browser, _, thread, key = owner
            text = "Как проверить интерес аудитории?" if owner is owners[0] else "Опишите пользу продукта."
            payload = {"message": text, "request_key": key, "revision": 1}
            start = monotonic()
            try:
                response = await browser.post(thread + "/messages", json=payload)
                elapsed = monotonic() - start
                assert response.status_code == 202, response.status_code
                data = response.json()
                assert data["state"] == "queued" and data["next_action"] == "poll", data["state"]
                assert data["poll_after_ms"] == 2000 and response.headers["retry-after"] == "2"
                mid = data["user_message"]["id"]
                submitted[mid] = start
                accepted[mid] = elapsed
            finally:
                await browser.aclose()

        async def drain():
            for _ in range(count):
                before = len(fixture.POSTS)
                assert await worker.once()
                end = monotonic()
                assert len(fixture.POSTS) == before + 3, (before, len(fixture.POSTS))
                finished[fixture.POSTS[before]] = end
            assert not await worker.once()

        await submit(owners[0])
        assert not fixture.POSTS
        async with asyncio.TaskGroup() as group:
            group.create_task(drain())
            await asyncio.wait_for(entered.wait(), 30)
            await asyncio.gather(*(submit(owner) for owner in owners[1:]))
        assert len(submitted) == count and all(browser.is_closed for browser, *_ in owners)
        assert peak == 1
        # The worker must commit all responses without any client polling.
        async with AsyncSessionLocal() as db:
            rows = list(await db.scalars(select(MarketingRun).where(MarketingRun.workflow_type == WORKSPACE_RECEIPT)))
            assert len(rows) == count and all(r.status == "completed" for r in rows)
            jobs = (await db.execute(select(Job, JobExecution).join(JobExecution)
                                     .where(Job.kind == "workspace.request"))).all()
            assert len(jobs) == count
            assert all(job.status == JobStatus.SUCCEEDED and execution.attempts == 1
                       and not execution.claim_token for job, execution in jobs)
            messages = {str(r.id): r for r in await db.scalars(select(WorkspaceMessage))}
            assert messages.keys() == submitted.keys()
            snapshots = list(await db.scalars(select(WorkspaceResultSnapshot)))
            assert len(snapshots) == count and {str(s.request_id) for s in snapshots} == messages.keys()
            assert all(s.state == "completed" and s.kind == "CHAT_REPLY" for s in snapshots)
            usage = {r.call_id: r for r in await db.scalars(select(WorkspaceProviderUsage))}
            sql = {r.call_id.hex: r for r in await db.scalars(select(ProviderSpendReservation))}
            budget = await db.get(ProviderSpendBudget, 1)
            assert not budget.held_microusd and not budget.blocked
            assert budget.charged_microusd == 25 * 3 * count

        mids = list(submitted)
        for _, name, thread, key in owners:
            async with client() as fresh:
                await fixture.account(fresh, name, False)
                receipt = await fixture.request(fresh, "GET", thread + "/requests/" + key)
                assert receipt["state"] == "completed"
                result = receipt["assistant_message"]["result"]
                assert result["result_kind"] == "CHAT_REPLY" and result["provenance"]["request_key"] == key
                assert result["presentation"]["payload"]["reply"] == fixture.ANSWER
                mid = receipt["user_message"]["id"]
                assert messages[mid].request_key == key
                other = mids[(mids.index(mid) + 1) % count]
                await fixture.request(fresh, "GET", f"/v2/messages/{other}/result", 404)

    calls = journal.inspect(fixture.AUTH)
    assert len(fixture.POSTS) == len(calls) == 3 * count and fixture.POSTS == list(calls)
    assert calls.keys() == dispatched.keys() == usage.keys() == sql.keys()
    assert all(r["state"] == "confirmed" and r["attempt"] == 1 for r in calls.values())
    assert len({r["replay"] for r in calls.values()}) == len(calls)
    assert len({r["operation"] for r in calls.values()}) == count
    waits, completions = [], []
    for mid, start in submitted.items():
        ids = [cid for cid, u in usage.items() if str(u.request_id) == mid]
        assert all(usage[cid].user_id == messages[mid].author_id and usage[cid].http_status == 200
                   and usage[cid].finished_at and sql[cid].charged_microusd == 25 for cid in ids)
        assert len({calls[cid]["operation"] for cid in ids}) == 1
        assert Counter(calls[cid]["stage"] for cid in ids) == Counter(["intent", "answer", "qc"])
        first = min(ids, key=dispatched.get)
        waits.append(dispatched[first] - start - accepted[mid])
        completions.append(finished[first] - start)
    assert max(completions) >= delay
    print("matrix", json.dumps({
        "authors": count, "delay": delay, "accepted": len(accepted), "max_ack_s": round(max(accepted.values()), 3),
        "max_wait_s": round(max(waits), 3), "max_completion_s": round(max(completions), 3),
        "drain_s": round(max(finished.values()) - min(submitted.values()), 3),
        "snapshots": len(snapshots), "posts": len(fixture.POSTS), "confirmed": len(calls), "held": budget.held_microusd, "peak": peak,
    }))


if __name__ == "__main__":
    if Path(".env").exists() or not __debug__:
        raise RuntimeError("Requires assertions and a clean checkout without .env")
    if sys.argv[1:] == ["--child"]:
        root, count, delay = json.load(sys.stdin)
        configure(root, count)
        asyncio.run(exercise(count, delay))
    else:
        cells = [tuple(map(int, sys.argv[1:]))] if sys.argv[1:] else CELLS
        assert all(cell in CELLS for cell in cells)
        with stores() as isolated, ThreadPoolExecutor(max_workers=6) as pool:
            jobs = [pool.submit(run_cell, cell, *isolated) for cell in cells]
            try:
                for job in as_completed(jobs):
                    print(job.result(), flush=True)
            finally:
                for job in jobs:
                    job.cancel()
