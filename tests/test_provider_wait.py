"""Regression for a second owner reaching the transport after the Web preclaim check."""
import asyncio
from uuid import uuid4

import httpx
import pytest

from app.config import settings
from app.llm import monetary_guard, spend_journal as journal
from app.llm.provider_admission import (
    ProviderBusy, ProviderDispatchPaused, ProviderJournalUnavailable, ProviderSpendUnknown, provider_admission,
)
from app.marketing_copilot.execution_store import _failure_reason
from app.models import ProviderSpendBudget
from tests.postgresql_support import mvp_database
from tests.test_dynamic_spend import runtime
from tests.test_provider_spend_postgresql import set_envelope
from tests.test_spend_journal import OK, WIRE, post


@pytest.mark.parametrize("event", ["cancel", "revoke", "timeout", "unknown", "confirm"])
def test_waiter_never_displaces_or_releases_another_reservation(runtime, monkeypatch, mvp_database, event):
    monkeypatch.setattr(monetary_guard, "AsyncSessionLocal", mvp_database)
    monkeypatch.setattr(settings, "PROVIDER_SPEND_GUARD_ENABLED", True)
    if event == "timeout":
        monkeypatch.setattr(journal, "_WAIT_SECONDS", 0)

    async def run():
        await set_envelope(mvp_database, 10)
        arrived = asyncio.Event()
        waiting = asyncio.Event()
        release = asyncio.Event()
        sent = []
        checks = 0

        async def hold(request):
            sent.append("first")
            arrived.set()
            await release.wait()
            return httpx.Response(503) if event == "unknown" else httpx.Response(200, json=OK)

        async def first():
            with journal.runtime_operation("telegram", [1, "key"], ["first"]):
                await post(hold)

        async def check():
            nonlocal checks
            checks += 1
            if checks >= 3:
                waiting.set()
                if event == "revoke":
                    raise ProviderDispatchPaused()

        async def second():
            def send(request):
                sent.append("second")
                return httpx.Response(200, json=OK)

            with provider_admission(check), journal.runtime_operation("telegram", [2, "key"], ["second"]):
                await post(send)

        task = asyncio.create_task(first())
        try:
            await asyncio.wait_for(arrived.wait(), 5)
            assert await journal.slot_busy()
            waiter = asyncio.create_task(second())
            if event != "timeout":
                await asyncio.wait_for(waiting.wait(), 5)
            if event == "cancel":
                waiter.cancel()
            if event in {"unknown", "confirm"}:
                release.set()
            if event == "confirm":
                await asyncio.wait_for(waiter, 5)
            else:
                expected = {"cancel": asyncio.CancelledError, "revoke": ProviderDispatchPaused,
                            "timeout": ProviderBusy, "unknown": ProviderSpendUnknown}
                with pytest.raises(expected[event]):
                    await asyncio.wait_for(waiter, 5)
            if not release.is_set():
                async with mvp_database() as db:
                    budget = await db.get(ProviderSpendBudget, 1)
                    assert budget.held_microusd == 1 and budget.charged_microusd == 0
            release.set()
            await task
            assert not await journal.slot_busy()
            assert sent == (["first", "second"] if event == "confirm" else ["first"])
            assert len(journal.inspect(runtime)) == len(sent)
            async with mvp_database() as db:
                budget = await db.get(ProviderSpendBudget, 1)
                assert budget.held_microusd == int(event == "unknown")
                assert budget.charged_microusd == (0 if event == "unknown" else len(sent))
        finally:
            release.set()
            await task
            await set_envelope(mvp_database, 0)

    asyncio.run(run())


def test_unverifiable_authority_and_refusal_have_distinct_reasons(runtime, monkeypatch):
    monkeypatch.setattr(settings, "PROVIDER_JOURNAL_PIN", "0" * 64)
    with journal.runtime_operation("workspace", [1, "key"], ["first"]), pytest.raises(ProviderJournalUnavailable) as err:
        asyncio.run(journal.standard(uuid4().hex, "text", WIRE, "main"))
    assert _failure_reason(err.value) == "provider_journal_unavailable"
    for extra, reason in (({}, "provider_refused"), ({"usage": {}}, "provider_spend_unknown")):
        response = httpx.Response(429, request=httpx.Request("POST", "https://example.invalid"),
                                  json={"error": {"code": "rate_limit_exceeded"}, **extra})
        with pytest.raises(httpx.HTTPStatusError) as error:
            response.raise_for_status()
        assert _failure_reason(error.value) == reason
    assert _failure_reason(RuntimeError("private")) is None
