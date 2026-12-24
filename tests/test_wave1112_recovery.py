"""Disposable recovery drills for the independent journal and its SQL consumers."""

import asyncio
from pathlib import Path
from uuid import UUID

import httpx
import pytest

from app.config import settings
from app.db import get_session
from app.llm import monetary_guard, spend_journal as journal
from app.llm.provider_admission import ProviderDispatchPaused
from app.main import app
from app.models import ProviderSpendBudget, ProviderSpendReservation
from tests.postgresql_support import mvp_database
from tests.test_dynamic_spend import ok, runtime
from tests.test_provider_spend_postgresql import set_envelope
from tests.test_recovery_read_postgresql import recovery_mode
from tests.test_spend_journal import post
from tests.test_web_auth_postgresql import actors
from tests.test_web_documents_postgresql import login, seed_result
from tests.test_web_session_http import client, configured


@pytest.mark.parametrize("lost", [False, True])
def test_dynamic_redelivery_after_sql_envelope_restore(runtime, mvp_database, monkeypatch, lost):
    """Even a mistakenly funded pre-call SQL image cannot authorize this delivery."""
    monkeypatch.setattr(monetary_guard, "AsyncSessionLocal", mvp_database)
    monkeypatch.setattr(settings, "PROVIDER_SPEND_GUARD_ENABLED", True)
    attempts = []

    def transport(request):
        attempts.append(request.method)
        if lost:
            raise httpx.ReadTimeout("response lost")
        return ok(request)

    async def deliver(actor):
        with journal.runtime_operation("telegram", ["telegram", actor, f"tg:{actor}:{actor}:7"], ["message"]):
            await post(transport)

    async def exercise():
        await set_envelope(mvp_database, 100)
        try:
            if lost:
                with pytest.raises(httpx.ReadTimeout):
                    await deliver(1)
            else:
                await deliver(1)
            before = journal.inspect(runtime)
            row, = before.values()
            assert row["state"] == ("unknown" if lost else "confirmed")
            assert row["maximum"] == 20
            async with mvp_database() as db:
                reservation = await db.get(ProviderSpendReservation, UUID(row["call"]))
                budget = await db.get(ProviderSpendBudget, 1)
                assert reservation.max_microusd == 1
                assert reservation.charged_microusd == (None if lost else 1)
                assert (budget.charged_microusd, budget.held_microusd) == ((0, 1) if lost else (1, 0))

            # Fault injection in the disposable test DB only. Drop the SQL evidence
            # while leaving the independent journal and its witness untouched.
            await set_envelope(mvp_database, 100)
            with pytest.raises(ProviderDispatchPaused):
                await deliver(1)
            if lost:
                with pytest.raises(ProviderDispatchPaused):
                    await deliver(2)
            assert attempts == ["POST"]
            assert journal.inspect(runtime) == before
            async with mvp_database() as db:
                budget = await db.get(ProviderSpendBudget, 1)
                assert budget.charged_microusd == budget.held_microusd == 0
        finally:
            await set_envelope(mvp_database, 0)

    asyncio.run(exercise())


def test_same_epoch_rollback_requires_external_recency_evidence(runtime, monkeypatch):
    """A consistent old pair can pass local verification. Keep dispatch closed."""
    files = (Path(runtime.path), Path(runtime.path + ".head"))
    previous = [file.read_bytes() for file in files]
    with journal.runtime_operation("telegram", [1, "key"], ["original"]):
        asyncio.run(post(ok))
    assert len(journal.inspect(runtime)) == 1
    latest_witness = files[1].read_bytes()
    monkeypatch.setattr(settings, "PROVIDER_DISPATCH_ENABLED", False)
    for file, data in zip(files, previous):
        file.write_bytes(data)
    assert journal.inspect(runtime) == {}
    assert files[1].read_bytes() != latest_witness
    with journal.runtime_operation("telegram", [1, "key"], ["original"]), pytest.raises(ProviderDispatchPaused):
        asyncio.run(post(lambda _: pytest.fail("dispatch during rollback")))


def test_lost_journal_witness_preserves_scoped_snapshot_reads(
    runtime, mvp_database, actors, configured, monkeypatch, tmp_path,
):
    async def database():
        async with mvp_database() as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_session, database)
    monkeypatch.setattr(settings, "WEB_WORKSPACE_ENABLED", True)

    async def exercise():
        async with client() as owner, client() as stranger:
            me = await login(owner, mvp_database, actors[0])
            await login(stranger, mvp_database, actors[1])
            org = me["memberships"][0]["organization"]["id"]
            project = (await owner.get(f"/v2/orgs/{org}/projects")).json()["items"][0]["id"]
            message, digest = await seed_result(mvp_database, UUID(project), UUID(org), me["user"]["id"])
            url = f"/v2/messages/{message}/result"
            expected = (await owner.get(url)).json()
            assert expected["stored"]["payload_sha256"] == digest
            witness = Path(runtime.path + ".head")
            witness.unlink()
            with journal.runtime_operation("telegram", [1, "new"], ["message"]), pytest.raises(ProviderDispatchPaused):
                await post(lambda _: pytest.fail("dispatch despite missing witness"))
            with recovery_mode(monkeypatch, tmp_path, mvp_database):
                assert (await owner.get(url)).json() == expected
                assert (await stranger.get(url)).status_code == 404
                assert (await owner.post(f"/v2/projects/{project}/threads", json={"kind": "copilot"})).status_code == 503
            assert not witness.exists()

    asyncio.run(exercise())
