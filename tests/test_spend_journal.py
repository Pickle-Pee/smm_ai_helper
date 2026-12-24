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
