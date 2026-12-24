"""Disposable PostgreSQL, actual admission/receipt paths and HTTPX adapter only."""
import asyncio
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import delete, func, select, update

from app.config import settings
from app.db import get_session
from app.llm import monetary_guard, spend_journal as journal
from app.main import app
from app.marketing_copilot.contracts import IntentKind
from app.marketing_copilot.production import build_production_copilot_api
from app.models import (
    Job, JobExecution, JobStatus, MarketingRun, Membership, OrganizationEntitlement, Project, ProjectBrand,
    ProviderSpendReservation, User, WorkspaceMessage, WorkspaceResultSnapshot,
)
from app.services import workspace_queue as queue
from app.services.worker_drain_service import WorkerDrainControl
from tests.postgresql_support import mvp_database
from tests.test_copilot_application import intent_model
from tests.test_provider_spend_postgresql import set_envelope
from tests.test_recovery_read_postgresql import recovery_mode
from tests.test_spend_journal import OK, WIRE, post
from tests.test_web_auth_postgresql import actors
from tests.test_web_documents_postgresql import login
from tests.test_web_session_http import client, configured
from tests.wave1112_acceptance import key


@pytest.mark.parametrize("event", [
    "restart", "cancel", "lost", "refused", "budget", "unknown_peer", "brand", "project", "deleted",
    "revoked", "quota", "epoch", "disabled", "corrupt", "expired", "orphan", "prior_stage", "cancel_restore",
])
def test_one_way_admission(mvp_database, configured, actors, monkeypatch, tmp_path, event):
    sessions = mvp_database

    async def database():
        async with sessions() as db:
            yield db

    def composition():
        # This lane never needs a Redis wakeup for generation.
        return build_production_copilot_api(sessions=sessions)

    monkeypatch.setitem(app.dependency_overrides, get_session, database)
    monkeypatch.setattr(monetary_guard, "AsyncSessionLocal", sessions)
    for flag in ("WEB_WORKSPACE_ENABLED", "WEB_WORKSPACE_AUTHENTICATED_DIALOGUE_ENABLED",
                 "PROVIDER_SPEND_GUARD_ENABLED", "WEB_USAGE_ENABLED"):
        monkeypatch.setattr(settings, flag, True)
    model = settings.DEFAULT_TEXT_MODEL_HARD
    monkeypatch.setattr(settings, "PROVIDER_TEXT_RATES_MICROUSD_PER_MILLION", {model: (1, 1), "fixture": (1, 1)})
    manifest = {"series": journal.digest("isolated"), "pricing": journal.pricing(), "total": [6, 0, 120],
                "policies": {
                    "workspace": {"limit": [3, 0, 60], "stages": {"intent": ["text", model, 2, 20]}},
                    "telegram": {"limit": [1, 0, 20], "stages": {"main": ["text", "fixture", 1, 20]}},
                }}
    auth = journal.provision(tmp_path / "independent", manifest)
    monkeypatch.setattr(settings, "PROVIDER_JOURNAL_PATH", auth.path)
    monkeypatch.setattr(settings, "PROVIDER_JOURNAL_PIN", auth.pin)
    monkeypatch.setattr(settings, "PROVIDER_RECOVERY_EPOCH", 1)
    monkeypatch.setitem(app.state._state, "copilot_api", composition())
    sends = []
    entered, release = asyncio.Event(), asyncio.Event()

    async def adapter(self, request):
        assert request.method == "POST"
        sends.append("web")
        if event == "lost":
            raise httpx.ReadTimeout("offline fault")
        if event == "refused":
            return httpx.Response(429, json={"error": {"code": "rate_limit_exceeded"}})
        if event == "restart":
            entered.set()
            await release.wait()
        output = await intent_model(IntentKind.LEAD_FUNNEL_CALCULATION)()
        return httpx.Response(200, json=dict(OK, output_text=output))

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", adapter)

    async def exercise():
        await set_envelope(sessions, 0 if event == "budget" else 100)
        async with client() as browser, client() as fresh, client() as peer:
            me = await login(browser, sessions, actors[0])
            org = UUID(me["memberships"][0]["organization"]["id"])
            async with sessions.begin() as db:
                project = await db.scalar(select(Project).where(Project.org_id == org))
                uid = project.created_by
                brand = await db.get(ProjectBrand, project.id)
                brand.product_description = "Offline scheduling"
            created = await browser.post(f"/v2/projects/{project.id}/threads", json={"kind": "copilot"})
            path = "/v2/threads/" + created.json()["id"]
            body = {"message": "Рассчитай лиды при бюджете 10000 и CPL 500", "revision": 1,
                    "request_key": key()}
            response = await browser.post(path + "/messages", json=body)
            assert response.status_code == 202 and response.headers["retry-after"] == "2", response.text
            data = response.json()
            assert (data["state"], data["next_action"], data["poll_after_ms"]) == ("queued", "poll", 2000)
            mid = UUID(data["user_message"]["id"])
            message = f"/v2/messages/{mid}"
            status = path + "/requests/" + body["request_key"]
            assert (await browser.get(path)).json()["in_flight"]["state"] == "queued"
            assert (await browser.post(path + "/messages", json=body)).json() == data
            await browser.aclose()
            api = composition()
            app.state.copilot_api = api
            worker = queue.WorkspaceWorker(sessions, api)
            await login(fresh, sessions, actors[0])
            await login(peer, sessions, actors[1])
            assert (await peer.post(message + "/cancel")).status_code == 404

            async def telegram():
                async def transport(request):
                    sends.append("telegram")
                    if event == "unknown_peer":
                        raise httpx.ReadTimeout("unknown")
                    entered.set()
                    await release.wait()
                    return httpx.Response(200, json=OK)
                with journal.runtime_operation("telegram", [actors[0], "telegram"], ["private"]):
                    await post(transport)

            async with sessions.begin() as db:
                row = await db.get(WorkspaceMessage, mid)
                original = row.generation_context
                if event == "brand":
                    (await db.get(ProjectBrand, project.id)).version += 1
                elif event == "project":
                    (await db.get(Project, project.id)).version += 1
                elif event == "deleted":
                    await db.execute(delete(Project).where(Project.id == project.id))
                elif event == "revoked":
                    await db.execute(update(Membership).where(Membership.org_id == org).values(revoked_at=func.now()))
                elif event == "quota":
                    db.add(OrganizationEntitlement(org_id=org, daily_requests=0))
                elif event == "corrupt":
                    row.input_json = {"message": "different"}
                elif event == "expired":
                    row.created_at -= timedelta(days=8)
            if event == "disabled":
                monkeypatch.setattr(settings, "WEB_WORKSPACE_AUTHENTICATED_DIALOGUE_ENABLED", False)
            if event == "unknown_peer":
                with pytest.raises(httpx.ReadTimeout):
                    await telegram()
            if event == "prior_stage":
                from app.services.workspace_execution import _workspace_identity, parse_scope
                from app.llm.provider_admission import provider_admission

                async def prior():
                    return await _workspace_identity(None, parse_scope(original["scope"]), row)
                with provider_admission(prior, workspace=True):
                    ticket = await journal.standard(uuid4().hex, "text", dict(WIRE, model=model), "intent")
                    await ticket.finish(httpx.Response(200, json=OK), True)
            if event == "cancel_restore":
                async with sessions() as db:
                    job = await db.get(Job, mid.hex)
                assert (await fresh.post(message + "/cancel")).status_code == 200
                # Simulate the stale SQL image only in the disposable DB.
                async with sessions.begin() as db:
                    await db.merge(job)
                    (await db.get(WorkspaceMessage, mid)).generation_context = original
            if event in {"epoch", "cancel_restore"}:
                updated = journal.reconcile(auth, None, journal.digest("offline checkpoint"))
                monkeypatch.setattr(settings, "PROVIDER_RECOVERY_EPOCH", updated.epoch)
            if event == "cancel":
                probe = queue._probe

                async def parked(operation):
                    entered.set()
                    await release.wait()
                    return await probe(operation)

                monkeypatch.setattr(queue, "_probe", parked)
                racing = asyncio.create_task(worker.once())
                await asyncio.wait_for(entered.wait(), 10)
                cancelled = await fresh.post(message + "/cancel")
                release.set()
                assert cancelled.status_code == 200 and cancelled.json()["next_action"] == "start_new_request"
                assert not await racing
            elif event == "restart":
                active = asyncio.create_task(telegram())
                await asyncio.wait_for(entered.wait(), 10)
                assert not await worker.once()
                assert (await fresh.get(status)).json()["state"] == "queued"
                release.set()
                await active
                entered.clear()
                release.clear()
                drain = WorkerDrainControl(sessions)
                try:
                    assert (await drain.pause())["drained"]
                    assert not await worker.once()
                finally:
                    await drain.resume()
                worker = queue.WorkspaceWorker(sessions, composition())
                from app.services.web_auth import SESSION_MANAGEMENT_LOCK
                async with sessions.begin() as revocation:
                    # Session management for an unrelated user must not stall this lane.
                    await revocation.execute(select(func.pg_advisory_xact_lock(SESSION_MANAGEMENT_LOCK, 1)))
                    active = asyncio.create_task(worker.once(mid.hex))
                    await asyncio.wait_for(entered.wait(), 15)
                try:
                    assert (await fresh.post(message + "/cancel")).status_code == 409
                    assert (await fresh.get(status)).json()["state"] == "running"
                    assert not await queue.WorkspaceWorker(sessions, api).once(mid.hex)
                    assert (await drain.status())["lanes"]["workspace"]["active_leases"] == 1
                finally:
                    release.set()
                assert await active
                async with sessions() as db:
                    assert await db.scalar(select(WorkspaceResultSnapshot.id).where(WorkspaceResultSnapshot.request_id == mid))
                with recovery_mode(monkeypatch, tmp_path, sessions):
                    assert (await fresh.get(message + "/result")).status_code == 200
                assert (await peer.get(message + "/result")).status_code == 404
                assert sends == ["telegram", "web"]
            elif event == "orphan":
                # Drop the entire execution after the atomic claim, including cleanup.
                async def crash(*args, **kwargs):
                    raise SystemExit()
                with monkeypatch.context() as patch:
                    patch.setattr(api, "execute_claimed_workspace", crash)
                    patch.setattr(worker, "_finish", crash)
                    with pytest.raises(SystemExit):
                        await worker.once()
                async with sessions.begin() as db:
                    (await db.get(JobExecution, mid.hex)).lease_until = datetime.now(timezone.utc) - timedelta(seconds=1)
                assert await queue.WorkspaceWorker(sessions, composition()).once()
            else:
                assert await worker.once()
            assert not await worker.once(mid.hex)
            expected = {
                "cancel": ("expired", "cancelled"), "restart": ("completed", None),
                "expired": ("expired", "recovery_window_elapsed"), "epoch": ("failed", "provider_paused"),
                "cancel_restore": ("failed", "provider_paused"), "budget": ("failed", "provider_budget_exhausted"),
                "refused": ("failed", "provider_refused"),
                **{k: ("ambiguous", "provider_spend_unknown") for k in ("lost", "unknown_peer", "orphan", "prior_stage")},
            }.get(event, ("failed", "context_changed"))
            result = await fresh.get(status)
            if event in {"deleted", "revoked"}:
                assert result.status_code == 404
            else:
                value = result.json()
                assert (value["state"], value["user_message"]["state_reason"]) == expected, value
                if event != "corrupt":
                    assert (await fresh.post(path + "/messages", json=body)).json()["state"] == expected[0]
            assert sends.count("web") == int(event in {"restart", "lost", "refused"})
            async with sessions() as db:
                job = await db.get(Job, mid.hex)
                assert job.status == (JobStatus.SUCCEEDED if event == "restart" else JobStatus.FAILED)
                assert await db.scalar(select(func.count()).select_from(ProviderSpendReservation)) == len(sends)
            if event not in {"epoch", "cancel_restore"}:
                calls = journal.inspect(auth)
                assert len(calls) == len(sends) + int(event == "prior_stage")
                if event in {"lost", "refused", "unknown_peer"}:
                    entry, = calls.values()
                    assert entry["state"] == ("refused" if event == "refused" else "unknown")

    async def run():
        try:
            await exercise()
        finally:
            await set_envelope(sessions, 0)
            async with sessions.begin() as db:
                await db.execute(delete(MarketingRun).where(MarketingRun.user_id.in_(
                    select(User.id).where(User.telegram_id.in_(actors)))))

    asyncio.run(run())
