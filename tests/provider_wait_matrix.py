"""Run with python -m pytest -q -s tests/provider_wait_matrix.py (offline, opt-in)."""
import asyncio
import json
import time

import httpx
import pytest

from app.config import settings
from app.llm import spend_journal as journal
from app.llm.provider_admission import ProviderDispatchPaused
from tests.test_spend_journal import MODEL, OK, post


@pytest.mark.parametrize("delay", [1, 5, 10, 15, 30, 60, 120])
@pytest.mark.parametrize("users", [2, 5, 10, 20])
def test_wait(tmp_path, monkeypatch, users, delay):
    """Hold only the first owner at the mock HTTP boundary, then drain the burst."""
    monkeypatch.setattr(settings, "PROVIDER_TEXT_RATES_MICROUSD_PER_MILLION", {MODEL: (1, 1)})
    auth = journal.provision(tmp_path / "authority", {
        "series": journal.digest([delay, users]), "pricing": journal.pricing(), "total": [users, 0, 20 * users],
        "policies": {"workspace": {"limit": [1, 0, 20], "stages": {"main": ["text", MODEL, 1, 20]}}},
    })
    monkeypatch.setattr(settings, "PROVIDER_JOURNAL_PATH", auth.path)
    monkeypatch.setattr(settings, "PROVIDER_JOURNAL_PIN", auth.pin)
    monkeypatch.setattr(settings, "PROVIDER_RECOVERY_EPOCH", 1)
    first = asyncio.Event()
    calls = set()
    inflight = peak = 0

    async def turn(i):
        async def handler(request):
            nonlocal inflight, peak
            assert request.method == "POST" and "authorization" not in request.headers and i not in calls
            calls.add(i)
            inflight += 1
            peak = max(inflight, peak)
            if i == 0:
                first.set()
                await asyncio.sleep(delay)
            inflight -= 1
            return httpx.Response(200, json=OK)

        if i:
            await asyncio.wait_for(first.wait(), timeout=5)
        with journal.runtime_operation("workspace", ["workspace", i, "key", 1], ["owner", i]):
            return await post(handler)

    async def run():
        return await asyncio.gather(*(turn(i) for i in range(users)), return_exceptions=True)

    started = time.monotonic()
    outcomes = asyncio.run(run())
    elapsed = round(time.monotonic() - started, 3)
    records = journal.inspect(auth)
    assert all(r["state"] == "confirmed" for r in records.values())
    assert peak == 1 and len(calls) == len(records)
    closed = sum(isinstance(item, ProviderDispatchPaused) for item in outcomes)
    print(json.dumps(dict(users=users, delay=delay, seconds=elapsed, posts=len(records), closed=closed,
                          peak=peak, maximum=sum(r["maximum"] for r in records.values()))))
    assert len(records) + closed == users
    assert closed == 0
