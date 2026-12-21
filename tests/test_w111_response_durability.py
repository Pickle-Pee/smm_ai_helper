"""Response-to-commit faults using synthetic data and mocked provider dispatch."""
import asyncio
from contextlib import asynccontextmanager
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.exc import OperationalError

from app.llm.openai_text import chat
from app.marketing_copilot.api_contracts import ExecuteRequest
from app.marketing_copilot.api_errors import CopilotAPIError
from app.marketing_copilot.contracts import IntentKind
from app.orchestration_runtime.retry_policy import RetryGovernanceError
from tests.postgresql_support import mvp_database
from tests.test_copilot_api_postgresql import configured, payload, remove_actor
from tests.test_graph_model_adapter import install_transport
from tests.test_module_executors import FakeModel
from tests.test_responses_workflow_governance import Storage, invoke


@pytest.mark.parametrize("status", [500, 502, 503, 504])
def test_unpriced_transport_never_reposts_unknown_server_outcome(monkeypatch, status):
    posts = []

    def respond(request):
        posts.append(request)
        return httpx.Response(status, json={})

    install_transport(monkeypatch, respond)
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(chat([{"role": "user", "content": "synthetic"}], "offline"))
    assert len(posts) == 1


def test_expired_unmarked_graph_claim_cannot_repeat_unknown_post(monkeypatch):
    posts = []

    def respond(request):
        posts.append(request)
        raise httpx.ReadTimeout("offline")

    install_transport(monkeypatch, respond)
    store = Storage(policy=False)

    async def exercise():
        with pytest.raises(httpx.ReadTimeout):
            await invoke(store.service(), store)
        with pytest.raises(RetryGovernanceError):
            await invoke(store.restart(), store)
        from dataclasses import replace
        store.item = replace(store.item, attempt=1)
        with pytest.raises(RetryGovernanceError):
            await invoke(store.service(), store)
        assert len(posts) == 1

    asyncio.run(exercise())


@pytest.mark.parametrize("boundary", ["cancel", "connection", "ack", "persistent"])
def test_claimed_result_survives_local_interruptions(mvp_database, boundary):
    async def exercise():
        actor = int(uuid4().hex[:12], 16)
        model = FakeModel()
        api = configured(mvp_database, IntentKind.POST_GENERATION, module_model=model)
        request = ExecuteRequest.model_validate(payload())
        saves = 0

        @asynccontextmanager
        async def sessions():
            nonlocal saves
            if model.calls:
                saves += 1
                if saves == 1 and boundary == "cancel":
                    caller.cancel()
                    await asyncio.sleep(0)
                if boundary == "persistent" or (boundary == "connection" and saves == 1):
                    raise OperationalError("temporary", {}, Exception())
            async with mvp_database() as db:
                yield db
            if boundary == "ack" and saves == 1:
                raise OperationalError("lost commit acknowledgement", {}, Exception())

        api.executions.sessions = sessions
        try:
            caller = asyncio.create_task(api.execute(actor, request))
            if boundary == "cancel":
                with pytest.raises(asyncio.CancelledError):
                    await caller
            elif boundary == "persistent":
                with pytest.raises(OperationalError):
                    await caller
            elif boundary == "ack":
                with pytest.raises(CopilotAPIError):
                    await caller
            else:
                assert (await caller).kind == "MODULE_RESULT"
            fresh = configured(mvp_database, IntentKind.POST_GENERATION, module_model=model)
            fresh.executions.wait_seconds = 0
            if boundary == "persistent":
                with pytest.raises(CopilotAPIError):
                    await fresh.execute(actor, request)
            else:
                saved = await fresh.saved_execution(actor, request.request_key)
                assert saved.kind == "MODULE_RESULT"
                assert await fresh.execute(actor, request) == saved
            assert saves == (1 if boundary == "cancel" else 2)
            assert len(model.calls) == 1
        finally:
            await remove_actor(mvp_database, actor)

    asyncio.run(exercise())


@pytest.mark.parametrize("kind", ["text", "image"])
def test_cancel_after_http_200_drains_usage_and_receipt(kind, monkeypatch):
    from app.llm import openai_images, usage_observer
    from app.llm.telemetry import responses_receipts

    observed = []

    async def started(*args):
        observed.append("usage_started")

    async def finished(*args):
        observed.append("usage_writing")
        caller.cancel()
        await asyncio.sleep(0)
        observed.append("usage_written")

    async def before(fields):
        observed.append("reserved")

    async def after(fields, text, payload):
        assert fields["outcome"] == "success" and text == "{}"
        observed.append("checkpoint")

    async def replay(payload):
        return None

    def send(request=None):
        observed.append("sent")
        return httpx.Response(200, json={"status": "completed", "output_text": "{}",
                                         "data": [{"b64_json": "YQ=="}]})

    async def image_send():
        return send()

    async def exercise():
        nonlocal caller
        with usage_observer.observe_usage((started, finished)), responses_receipts((before, after, replay)):
            operation = (chat([{"role": "user", "content": "synthetic"}], "offline") if kind == "text"
                         else openai_images._observed_image_post("test", image_send))
            caller = asyncio.create_task(operation)
            with pytest.raises(asyncio.CancelledError):
                await caller

    caller = None
    install_transport(monkeypatch, send)
    asyncio.run(exercise())
    expected = ["usage_started", "sent", "usage_writing", "usage_written"]
    assert observed == (["reserved", *expected, "checkpoint"] if kind == "text" else expected)
