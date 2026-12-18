"""Offline media trust-boundary and independent delivery regression evidence."""
import asyncio
import base64
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from aiogram.exceptions import TelegramRetryAfter
from aiogram.methods import SendMessage

from bot import backend, delivery


PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAE0lEQVR4nGNkaGBgYGBgAhEMDAAGKgCE2O/yUgAAAABJRU5ErkJggg==")


def run(coro):
    return asyncio.run(coro)


@pytest.mark.parametrize("url", [None, 123, "https://evil.example/images/a.png", "//evil.example/images/a.png", "/tasks/1", "/images/../tasks/1", "/images/a.png?token=secret", "http://user:pass@test/images/a.png"])
def test_image_rejects_untrusted_url_before_sending_credentials(monkeypatch, url):
    monkeypatch.setattr(backend.settings, "API_BASE_URL", "http://test")
    calls = []
    async def check():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: calls.append(request))) as client:
            with pytest.raises(backend.BackendError):
                await backend.fetch_image(client, url, 123)
        assert calls == []
    run(check())


def test_image_streams_owned_backend_resource_and_rejects_redirect(monkeypatch):
    monkeypatch.setattr(backend.settings, "API_BASE_URL", "http://test")
    def handler(request):
        assert request.headers["X-Telegram-User-ID"] == "123"
        return httpx.Response(302, headers={"location": "https://evil.example/file"})
    async def check():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True) as client:
            with pytest.raises(backend.BackendError):
                await backend.fetch_image(client, "/images/a.png", 123)
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=PNG, headers={"content-type": "image/png"}))) as client:
            assert await backend.fetch_image(client, "http://test/images/a.png", 123) == PNG
    run(check())


def test_image_rejects_declared_and_streamed_oversize(monkeypatch):
    monkeypatch.setattr(backend.settings, "API_BASE_URL", "http://test")
    monkeypatch.setattr(backend, "MAX_IMAGE_BYTES", 4)
    async def check():
        for response in (httpx.Response(200, headers={"content-length": "5"}), httpx.Response(200, content=b"12345")):
            async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: response)) as client:
                with pytest.raises(backend.BackendError):
                    await backend.fetch_image(client, "/images/a.png", 123)
    run(check())


@pytest.mark.parametrize("response", [httpx.Response(200, text="not json"), httpx.Response(200, json=None), httpx.Response(500, json={"detail": "SQL secret traceback"}), httpx.Response(422, json=["wrong schema"])])
def test_backend_errors_are_controlled_and_do_not_expose_response(monkeypatch, response):
    real_client = httpx.AsyncClient
    monkeypatch.setattr(backend.settings, "API_BASE_URL", "http://test")
    monkeypatch.setattr(backend.httpx, "AsyncClient", lambda **kw: real_client(transport=httpx.MockTransport(lambda r: response), **kw))
    async def check():
        with pytest.raises(backend.BackendError) as error:
            await backend.request("GET", "/workflows", 123)
        assert "SQL" not in str(error.value)
    run(check())


@pytest.mark.parametrize("outcome", ["success", "retry_after", "send_failure", "lost_ack", "cancel"])
def test_delivery_acks_current_claim_without_regeneration(monkeypatch, outcome):
    monkeypatch.setattr(delivery.settings, "API_BASE_URL", "http://test")
    calls, acks = [], []
    def handler(request):
        calls.append(request.url.path)
        if request.url.path.endswith("/claim"):
            return httpx.Response(200, json={"delivery_id": "d1", "claim_token": "fenced-token", "telegram_id": 123, "payload": {"kind": "text", "text": "saved"}})
        if request.url.path.endswith("/dispatch"):
            return httpx.Response(200, json={"accepted": True})
        import json
        acks.append(json.loads(request.content))
        if outcome == "lost_ack":
            raise httpx.ReadTimeout("ack unknown")
        return httpx.Response(200, json={"accepted": True})
    error = {"retry_after": TelegramRetryAfter(method=SendMessage(chat_id=123, text="saved"), message="wait", retry_after=45), "send_failure": RuntimeError("offline"), "cancel": asyncio.CancelledError()}.get(outcome)
    bot = SimpleNamespace(send_message=AsyncMock(side_effect=error, return_value=SimpleNamespace(message_id=9)))
    async def check():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            if outcome in {"lost_ack", "cancel"}:
                with pytest.raises(httpx.ReadTimeout if outcome == "lost_ack" else asyncio.CancelledError):
                    await delivery.deliver_once(bot, client)
            elif outcome == "send_failure":
                assert not await delivery.deliver_once(bot, client)
            else:
                assert await delivery.deliver_once(bot, client)
        assert bot.send_message.await_count == 1
        if outcome in {"cancel", "send_failure"}:
            assert not acks
        else:
            assert acks[0]["claim_token"] == "fenced-token"
            if outcome == "retry_after":
                assert acks[0]["retry_after"] == 45 and acks[0]["retryable"]
            elif outcome == "lost_ack":
                assert len(acks) == 2 and acks[0] == acks[1] and acks[0]["message_id"] == 9
            else:
                assert acks[0]["message_id"] == 9
        assert all("delivery" in path for path in calls)
    run(check())


@pytest.mark.parametrize(("mime", "content"), [
    ("image/jpeg", PNG), ("image/png", b"\xff\xd8not-png"), ("image/png", PNG[:28]),
])
def test_telegram_document_fails_closed_for_wrong_mime_or_corrupt_bytes(monkeypatch, mime, content):
    monkeypatch.setattr(backend.settings, "API_BASE_URL", "http://test")

    async def check():
        response = httpx.Response(200, content=content, headers={"content-type": mime})
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: response)) as client:
            with pytest.raises(backend.BackendError):
                await backend.fetch_image(client, "/images/asset.png", 123)
    run(check())


def test_result_download_after_telegram_failure_is_get_only(monkeypatch):
    from aiogram.exceptions import TelegramBadRequest
    from aiogram.methods import SendDocument
    from bot.handlers.workflow import saved_run
    from tests.test_telegram_copilot import message, patch_http, text_sent

    rid = "d" * 32
    calls = []

    def respond(request):
        calls.append(request.method)
        assert request.headers["X-Telegram-User-ID"] == "123"
        if request.url.path == "/images/asset.png":
            return httpx.Response(200, content=PNG, headers={"content-type": "image/png"})
        assert request.url.path == "/workflows/" + rid
        artifact = {"run_id": rid, "schema_version": "telegram_image_artifact.v1", "step": "image",
                    "images": [{"image_id": "asset", "url": "/images/asset.png"}]}
        return httpx.Response(200, json={"run_id": rid, "status": "completed", "current_step": "image",
            "error": None, "missing_fields": [], "artifacts": {"image": artifact}, "jobs": [], "delivery": []})

    patch_http(monkeypatch, respond)
    msg = message("/result " + rid)
    failed = TelegramBadRequest(method=SendDocument(chat_id=123, document="fixture"), message="failed")
    msg.answer_document = AsyncMock(side_effect=[failed, None])
    run(saved_run(msg))
    assert "Повторите /result" in text_sent(msg)
    run(saved_run(msg))
    assert calls == ["GET"] * 4
    assert [call.args[0].data for call in msg.answer_document.await_args_list] == [PNG, PNG]


def test_interleaved_png_claims_keep_recipient_and_bytes_after_network_loss(monkeypatch):
    import io
    import json
    from PIL import Image

    monkeypatch.setattr(backend.settings, "API_BASE_URL", "http://test")
    buffer = io.BytesIO()
    Image.new("RGB", (4, 4), "red").save(buffer, "PNG")
    images = {123: PNG, 456: buffer.getvalue()}
    claims = iter([(123, "a"), (456, "b"), (123, "c")])
    reads, acks = [], []

    def respond(request):
        path = request.url.path
        if path == "/internal/delivery/v2/claim":
            owner, token = next(claims)
            return httpx.Response(200, json={
                "delivery_id": str(owner), "claim_token": token, "telegram_id": owner,
                "payload": {"kind": "image", "image_id": f"asset{owner}"},
            })
        if path.endswith("/dispatch"):
            return httpx.Response(200, json={"accepted": True})
        if path.endswith("/ack"):
            acks.append((path, json.loads(request.content)))
            return httpx.Response(200, json={"accepted": True})
        owner = int(request.headers["X-Telegram-User-ID"])
        reads.append((request.method, owner, path))
        if len(reads) == 1:
            raise httpx.ReadTimeout("interrupted PNG download")
        return httpx.Response(200, content=images[owner], headers={"content-type": "image/png"})

    async def check():
        bot = SimpleNamespace(send_document=AsyncMock(side_effect=[
            SimpleNamespace(message_id=7), SimpleNamespace(message_id=8)]))
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            for _ in range(3):
                assert await delivery.deliver_once(bot, client)
        assert reads == [("GET", uid, f"/images/asset{uid}.png") for uid in (123, 456, 123)]
        assert [(c.args[0], c.args[1].data) for c in bot.send_document.await_args_list] == [
            (456, images[456]), (123, images[123])]
        assert acks == [
            ("/internal/delivery/123/ack", {"claim_token": "a", "retryable": True}),
            ("/internal/delivery/456/ack", {"claim_token": "b", "message_id": 7}),
            ("/internal/delivery/123/ack", {"claim_token": "c", "message_id": 8}),
        ]

    run(check())
