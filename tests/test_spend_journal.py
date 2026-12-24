"""Real independent transactions and HTTPX egress, no provider network."""
import asyncio
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from app.config import settings
from app.llm import openai_text, spend_journal as j
from app.llm.provider_admission import ProviderDispatchPaused as Closed, native_fixture, native_digest
from app.llm.staging_policy import StagingProviderDenied, validate_staging_payload, OFFICIAL_BASE
from app.schemas import ImageGenerateRequest
from tests.postgresql_support import mvp_database
from tests.test_workspace_staging_policy import reviewed

MODEL = "fixture"
WIRE = {"model": MODEL, "max_output_tokens": 400, "input": [{"role": "user", "content": "private text"}]}
OP = "d" * 64
OK = {"status": "completed", "output_text": "private reply", "usage": {"input_tokens": 2, "output_tokens": 1}}


@pytest.fixture
def campaign(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "PROVIDER_TEXT_RATES_MICROUSD_PER_MILLION", {MODEL: (1, 1)})
    plan = {"series": "a"*64, "pricing": j.pricing(), "total": [3, 0, 60],
            "operations": {OP: {"limit": [2, 0, 40], "stages": {"main": ["text", MODEL, 2, 20]},
                                "wires": {j.digest(WIRE): "main"}}}}
    auth = j.provision(tmp_path / "series", plan)
    monkeypatch.setattr(settings, "PROVIDER_JOURNAL_PATH", auth.path)
    monkeypatch.setattr(settings, "PROVIDER_JOURNAL_PIN", auth.pin)
    monkeypatch.setattr(settings, "PROVIDER_RECOVERY_EPOCH", 1)
    return auth, plan


async def post(handler, payload=WIRE):
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        return await openai_text._post_response(client, OFFICIAL_BASE + "/responses", headers={},
                                                payload=payload, single_attempt=True)


@pytest.mark.parametrize("failure", ["timeout", "wrong_model", "bad_usage", "response", "no_ack", "success"])
def test_no_resend_even_with_fresh_call_id(campaign, monkeypatch, failure):
    auth, _ = campaign
    posts = []
    original = j._transaction

    def lose_ack(authority, transition, *args):
        result = original(authority, transition, *args)
        if transition is j._reserve:
            raise Closed()
        return result

    def send(request):
        row, = j.inspect(auth).values()
        assert row["state"] == "dispatching" and row["maximum"] == 20
        posts.append(request.method)
        if failure == "timeout":
            raise httpx.ReadTimeout("lost")
        if failure == "response":
            return httpx.Response(503)
        body = dict(OK)
        if failure == "wrong_model":
            body["model"] = "other"
        if failure == "bad_usage":
            body["usage"] = {}
        return httpx.Response(200, json=body)

    if failure == "no_ack":
        monkeypatch.setattr(j, "_transaction", lose_ack)
    if failure in ("timeout", "no_ack"):
        with pytest.raises((httpx.ReadTimeout, Closed)):
            asyncio.run(post(send))
    else:
        asyncio.run(post(send))
    monkeypatch.setattr(j, "_transaction", original)
    with pytest.raises(Closed):
        asyncio.run(post(send))
    row, = j.inspect(auth).values()
    assert row["state"] == {"no_ack": "reserved", "success": "confirmed"}.get(failure, "unknown")
    assert posts == ([] if failure == "no_ack" else ["POST"])
    assert b"private" not in Path(auth.path).read_bytes()


def test_only_confirmed_refusal_can_consume_second_attempt(campaign):
    auth, _ = campaign
    asyncio.run(post(lambda _: httpx.Response(429, json={"error": {"code": "rate_limit_exceeded"}})))
    asyncio.run(post(lambda _: httpx.Response(200, json=OK)))
    first, second = j.inspect(auth).values()
    assert first["replay"] == second["replay"] and first["call"] != second["call"]
    assert (first["state"], second["state"], second["attempt"]) == ("refused", "confirmed", 2)
    with pytest.raises(Closed):
        asyncio.run(post(lambda _: pytest.fail("over budget")))


@pytest.mark.parametrize("fault", ["missing", "empty", "wrong_pin", "new_copy", "stale", "epoch", "pricing", "wire"])
def test_no_implicit_reinitialization(campaign, tmp_path, monkeypatch, fault):
    auth, plan = campaign
    path = Path(auth.path)
    payload = WIRE
    if fault == "missing":
        path.unlink()
    elif fault == "empty":
        path.write_bytes(b"")
    elif fault == "wrong_pin":
        monkeypatch.setattr(settings, "PROVIDER_JOURNAL_PIN", "0"*64)
    elif fault == "new_copy":
        other = j.provision(tmp_path / "other", plan)
        monkeypatch.setattr(settings, "PROVIDER_JOURNAL_PATH", other.path)
    elif fault == "stale":
        before = path.read_bytes()
        asyncio.run(post(lambda _: httpx.Response(200, json=OK)))
        path.write_bytes(before)
    elif fault == "epoch":
        monkeypatch.setattr(settings, "PROVIDER_RECOVERY_EPOCH", 2)
    elif fault == "pricing":
        monkeypatch.setattr(settings, "PROVIDER_TEXT_RATES_MICROUSD_PER_MILLION", {MODEL: (2, 1)})
    elif fault == "wire":
        payload = dict(WIRE, temperature=1)
    with pytest.raises(Closed):
        asyncio.run(post(lambda _: pytest.fail("unexpected egress"), payload))
    if fault == "missing":
        assert not path.exists()


def test_epoch_fences_stale_senders_without_refunding_or_reopening_stage(campaign, monkeypatch):
    auth, _ = campaign
    asyncio.run(post(lambda _: httpx.Response(503)))
    call, = j.inspect(auth)
    with pytest.raises(Closed):
        j.reconcile(auth, call, "")
    updated = j.reconcile(auth, call, j.digest("offline reconciliation"))
    assert updated == replace(auth, epoch=2)
    with pytest.raises(Closed):
        j.inspect(auth)
    monkeypatch.setattr(settings, "PROVIDER_RECOVERY_EPOCH", 2)
    with pytest.raises(Closed):
        asyncio.run(post(lambda _: pytest.fail("reopened")))
    assert j.inspect(updated)[call]["maximum"] == 20


def test_last_slot_serializes_independent_writers(campaign):
    auth, _ = campaign

    async def race():
        return await asyncio.gather(*(j.standard(uuid4().hex, "text", WIRE, "main")
                                      for _ in range(12)), return_exceptions=True)

    outcomes = asyncio.run(race())
    assert sum(isinstance(x, Closed) for x in outcomes) == 11
    assert len(j.inspect(auth)) == 1


def test_native_fixture_needs_both_actor_input_and_wire_approval(reviewed, monkeypatch):
    source = native_digest(1, "image", "lamp", ["auto", "auto", 1])
    monkeypatch.setattr(settings, "WEB_WORKSPACE_STAGING_INPUT_SHA256", {source})
    image = ImageGenerateRequest(message="lamp", request_key="one")
    for actor, variants in [(2, 1), (1, 2), (1, 1)]:
        with native_fixture(actor, image.model_copy(update={"variants": variants}), "image", None):
            if (actor, variants) != (1, 1):
                with pytest.raises((Closed, StagingProviderDenied)):
                    validate_staging_payload(OFFICIAL_BASE + "/responses", reviewed, 1024)
                    asyncio.run(j.check_provider_admission())
            else:
                assert asyncio.run(j.check_provider_admission()) == source
                with pytest.raises(StagingProviderDenied):
                    validate_staging_payload(OFFICIAL_BASE + "/responses", dict(reviewed, temperature=1), 1024)


@pytest.mark.parametrize("cut", ["reserve", "receipt"])
def test_real_commit_ack_loss_with_independent_wire_fence(campaign, mvp_database, monkeypatch, cut):
    from contextlib import asynccontextmanager
    from sqlalchemy.exc import OperationalError
    from app.llm import monetary_guard
    from app.models import ProviderSpendBudget
    from tests.test_provider_spend_postgresql import set_envelope

    auth, _ = campaign
    commits = []
    sends = []

    @asynccontextmanager
    async def lost_ack():
        async with mvp_database() as db:
            yield db
        commits.append(True)
        if len(commits) == (1 if cut == "reserve" else 2):
            raise OperationalError("lost commit acknowledgement", {}, Exception())

    monkeypatch.setattr(monetary_guard, "AsyncSessionLocal", lost_ack)
    monkeypatch.setattr(settings, "PROVIDER_SPEND_GUARD_ENABLED", True)

    def send(request):
        sends.append(request.method)
        return httpx.Response(200, json=OK)

    async def exercise():
        await set_envelope(mvp_database, 100)
        try:
            if cut == "reserve":
                with pytest.raises(Closed):
                    await post(send)
                assert not sends and not j.inspect(auth)
            else:
                await post(send)
                with pytest.raises(Closed):
                    await post(send)
                assert sends == ["POST"]
                row, = j.inspect(auth).values()
                assert row["state"] == "confirmed"
            async with mvp_database() as db:
                budget = await db.get(ProviderSpendBudget, 1)
                assert budget.held_microusd == int(cut == "reserve")
                assert budget.charged_microusd == int(cut == "receipt")
        finally:
            await set_envelope(mvp_database, 0)

    asyncio.run(exercise())


def test_stop_after_durable_dispatch_transition_prevents_post(campaign, monkeypatch):
    auth, _ = campaign
    transaction = j._transaction

    def stop_after_write(authority, transition, *args):
        result = transaction(authority, transition, *args)
        if transition is j._advance:
            monkeypatch.setattr(settings, "PROVIDER_DISPATCH_ENABLED", False)
        return result

    monkeypatch.setattr(j, "_transaction", stop_after_write)
    with pytest.raises(Closed):
        asyncio.run(post(lambda _: pytest.fail("stopped")))
    row, = j.inspect(auth).values()
    assert row["state"] == "dispatching"


def test_native_handoff_requires_the_exact_saved_conversation():
    from unittest.mock import AsyncMock, MagicMock

    from app.marketing_copilot.api_contracts import ExecuteRequest
    from app.marketing_copilot.api_errors import ProviderUnavailable
    from app.marketing_copilot.execution_store import ExecutionStore, WORKFLOW_TYPE, fingerprint
    from app.models import MarketingRun

    key = "tg:71:71:81"
    request = ExecuteRequest(request_key=key, message="test", context_version=0)
    row = MarketingRun(user_id=7, workflow_type=WORKFLOW_TYPE, status="completed",
                       state_json={"response": {"kind": "CONVERSATION"}},
                       input_json={"fingerprint": fingerprint(request)})
    sessions = MagicMock()
    get = sessions.return_value.__aenter__.return_value.get = AsyncMock(return_value=row)
    store = ExecutionStore(sessions)
    asyncio.run(store.require_conversation_source(7, key, "test", 0))
    get.assert_awaited_once_with(MarketingRun, store.identity(7, key))
    for owner, text, version in ((7, "changed", 0), (7, "test", None), (8, "test", 0)):
        with pytest.raises(ProviderUnavailable):
            asyncio.run(store.require_conversation_source(owner, key, text, version))
    row.state_json = {"response": {"kind": "NEEDS_INPUT"}}
    with pytest.raises(ProviderUnavailable):
        asyncio.run(store.require_conversation_source(7, key, "test", 0))
    get.return_value = None
    with pytest.raises(ProviderUnavailable):
        asyncio.run(store.require_conversation_source(7, key, "test", 0))
