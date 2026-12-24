import asyncio
import io
import json
from unittest.mock import AsyncMock

import httpx
import pytest
from PIL import Image

from app.config import settings
from app.llm import openai_images
from app.llm.openai_images import ImageGenerationOutcomeUnknown, generate_image
from app.services import image_orchestrator, safe_http, telegram_brand_selection as selection
from app.worker import transient_provider_failure
from tests.test_graph_model_adapter import install_transport


def png(color):
    buffer = io.BytesIO()
    Image.new("RGB", (32, 32), color).save(buffer, format="PNG")
    return buffer.getvalue()


def test_variants_and_owners_receive_their_own_provider_outputs(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "IMAGE_STORAGE_PATH", str(tmp_path))
    orchestrator = image_orchestrator.ImageOrchestrator()
    monkeypatch.setattr(orchestrator.brief_agent, "run", AsyncMock(return_value={
        "mode": "simple", "background_prompt": "A shared synthetic prompt",
    }))

    provider = AsyncMock(side_effect=[png("red"), png("green"), png("blue")])
    monkeypatch.setattr(image_orchestrator, "generate_image", provider)

    async def run():
        first = await orchestrator.generate("telegram", "post", "Same brief", {}, None, variants=2, user_id="101")
        second = await orchestrator.generate("telegram", "post", "Same brief", {}, None, user_id="102")
        reader = image_orchestrator.ImageOrchestrator()
        first_paths = [reader.resolve_image_path(image_id, user_id="101") for image_id in first["image_ids"]]
        second_path = reader.resolve_image_path(second["image_ids"][0], user_id="102")
        assert len({path.read_bytes() for path in (*first_paths, second_path)}) == 3
        assert reader.resolve_image_path(first["image_ids"][0], user_id="102") is None
        assert [call.kwargs["user"] for call in provider.await_args_list] == ["101", "101", "102"]

    asyncio.run(run())


def test_low_confidence_hybrid_generates_only_the_displayed_background(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "IMAGE_STORAGE_PATH", str(tmp_path))
    orchestrator = image_orchestrator.ImageOrchestrator()
    monkeypatch.setattr(orchestrator.brief_agent, "run", AsyncMock(return_value={
        "mode": "hybrid", "confidence": "low", "background_prompt": "A studio backdrop",
    }))
    provider = AsyncMock(return_value=png("green"))
    monkeypatch.setattr(image_orchestrator, "generate_image", provider)

    result = asyncio.run(orchestrator.generate(
        "telegram", "post", "Same brief", {}, {"headline": "Example"}, user_id="101",
    ))

    assert len(result["image_ids"]) == 1
    provider.assert_awaited_once()
    assert provider.await_args.kwargs["prompt"] == "A studio backdrop"


@pytest.mark.parametrize("failure", [
    "read_timeout", "write_error", "server_error", "missing_image", "invalid_encoding", "download_timeout",
])
def test_ambiguous_generation_never_sends_another_post(monkeypatch, failure):
    requests = []

    def respond(request):
        requests.append(request.method)
        if request.method == "GET" or failure == "read_timeout":
            raise httpx.ReadTimeout("synthetic timeout", request=request)
        if failure == "write_error":
            raise httpx.WriteError("synthetic interruption", request=request)
        if failure == "server_error":
            return httpx.Response(502)
        images = {
            "missing_image": [],
            "invalid_encoding": [{"b64_json": "*"}],
            "download_timeout": [{"url": "https://image.test/artifact"}],
        }
        return httpx.Response(200, json={"data": images[failure]})

    if failure == "download_timeout":
        async def download(url, **options):
            return respond(httpx.Request("GET", url))

        monkeypatch.setattr(openai_images, "fetch_public", download)
    install_transport(monkeypatch, respond)
    with pytest.raises(ImageGenerationOutcomeUnknown) as caught:
        asyncio.run(generate_image("prompt", "1024x1024", "gpt-image-1"))
    assert requests == (["POST", "GET"] if failure == "download_timeout" else ["POST"])
    assert not transient_provider_failure(caught.value)


@pytest.mark.parametrize("outcome", ["accepted", "oversize", "insecure_redirect"])
def test_provider_media_uses_bounded_https_transport(monkeypatch, outcome):
    artifact = png("green")
    media_requests = []

    def media_response(request):
        media_requests.append(request)
        if outcome == "insecure_redirect":
            return httpx.Response(302, headers={"location": "http://cdn.test/artifact"})
        return httpx.Response(200, stream=ArtifactStream())

    class ArtifactStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield artifact[:20]
            yield artifact[20:]

    def provider_response(request):
        assert request.method == "POST"
        return httpx.Response(200, json={"data": [{"url": "https://cdn.test/artifact"}]})

    original_client = httpx.AsyncClient

    def client(**kwargs):
        kwargs.setdefault("transport", httpx.MockTransport(provider_response))
        return original_client(**kwargs)

    from tests.mock_provider import isolate_wire_test
    isolate_wire_test(monkeypatch)
    monkeypatch.setattr(httpx, "AsyncClient", client)
    monkeypatch.setattr(safe_http, "PublicHTTPTransport", lambda: httpx.MockTransport(media_response))
    if outcome == "oversize":
        monkeypatch.setattr(openai_images, "MAX_IMAGE_DOWNLOAD_BYTES", len(artifact) - 1)

    if outcome == "accepted":
        assert asyncio.run(generate_image("prompt", "1024x1024", "gpt-image-1")) == artifact
    else:
        with pytest.raises(ImageGenerationOutcomeUnknown, match="usable image"):
            asyncio.run(generate_image("prompt", "1024x1024", "gpt-image-1"))
    assert len(media_requests) == 1
    assert media_requests[0].headers["accept"] == "image/*"
    assert "authorization" not in media_requests[0].headers


def test_connect_timeout_before_send_can_retry(monkeypatch):
    attempts = []

    def respond(request):
        attempts.append(request.method)
        if len(attempts) == 1:
            raise httpx.ConnectTimeout("synthetic connect timeout", request=request)
        return httpx.Response(200, json={"data": [{"b64_json": "eA=="}]})

    install_transport(monkeypatch, respond)
    monkeypatch.setattr(settings, "HTTP_RETRIES", 1)
    monkeypatch.setattr(settings, "HTTP_BACKOFF", 0)
    assert asyncio.run(generate_image("prompt", "1024x1024", "gpt-image-1")) == b"x"
    assert attempts == ["POST", "POST"]


@pytest.mark.parametrize("first_outcome", ["safe_connect_failure", "verification_rejection"])
def test_revocation_prevents_second_image_post(monkeypatch, first_outcome):
    reference = {"project_id": "fixture", "brand_version": 3, "proof_key": "link:fixture"}
    admission = AsyncMock(side_effect=[None, selection.SelectionUnavailable()])
    monkeypatch.setattr(selection, "_recheck_generation_reference", admission)
    monkeypatch.setattr(settings, "HTTP_RETRIES", 1)
    monkeypatch.setattr(settings, "HTTP_BACKOFF", 0)
    monkeypatch.setattr(settings, "FALLBACK_IMAGE_MODEL", "dall-e-3")
    attempts = []

    def respond(request):
        attempts.append(request.method)
        if first_outcome == "safe_connect_failure":
            raise httpx.ConnectTimeout("synthetic connect timeout", request=request)
        return httpx.Response(403, text="must be verified: verify organization")

    install_transport(monkeypatch, respond)

    async def run():
        with selection.selected_brand_provider(123, reference):
            with pytest.raises(selection.SelectionUnavailable):
                await generate_image("prompt", "1024x1024", "gpt-image-1")

    asyncio.run(run())
    assert attempts == ["POST"]
    assert admission.await_count == 2


def test_explicit_verification_rejection_allows_existing_fallback(monkeypatch):
    monkeypatch.setattr(settings, "FALLBACK_IMAGE_MODEL", "dall-e-3")
    models = []

    def respond(request):
        models.append(json.loads(request.content)["model"])
        if len(models) == 1:
            return httpx.Response(403, text="Organization must be verified. Verify organization.")
        return httpx.Response(200, json={"data": [{"b64_json": "eA=="}]})

    install_transport(monkeypatch, respond)
    assert asyncio.run(generate_image("prompt", "1024x1024", "gpt-image-2.5-flare")) == b"x"
    assert models == ["gpt-image-2.5-flare", "dall-e-3"]


def test_default_image_model_uses_the_current_openai_request_contract(monkeypatch):
    monkeypatch.delenv("DEFAULT_IMAGE_MODEL", raising=False)
    monkeypatch.delenv("FALLBACK_IMAGE_MODEL", raising=False)
    defaults = type(settings)(_env_file=None)
    payloads = []

    def respond(request):
        payloads.append(json.loads(request.content))
        return httpx.Response(200, json={"data": [{"b64_json": "eA=="}]})

    install_transport(monkeypatch, respond)
    image = asyncio.run(generate_image("prompt", "1536x1024", defaults.DEFAULT_IMAGE_MODEL, user="fixture"))

    assert image == b"x"
    assert defaults.FALLBACK_IMAGE_MODEL == ""
    assert payloads == [{
        "model": "gpt-image-2.5-flare", "prompt": "prompt", "size": "1536x1024",
        "quality": "auto", "user": "fixture",
    }]


@pytest.mark.parametrize("fallback", ["", "gpt-image-2.5-flare"])
def test_verification_rejection_does_not_repeat_without_a_distinct_opt_in(monkeypatch, fallback):
    monkeypatch.setattr(settings, "FALLBACK_IMAGE_MODEL", fallback)
    attempts = []

    def respond(request):
        attempts.append(request.method)
        return httpx.Response(403, text="Organization must be verified. Verify organization.")

    install_transport(monkeypatch, respond)
    with pytest.raises(httpx.HTTPStatusError, match="403"):
        asyncio.run(generate_image("prompt", "1024x1024", "gpt-image-2.5-flare"))
    assert attempts == ["POST"]


def test_conflicting_image_refusal_cannot_trigger_fallback(monkeypatch):
    monkeypatch.setattr(settings, "FALLBACK_IMAGE_MODEL", "dall-e-3")
    posts = []

    def respond(request):
        posts.append(request)
        return httpx.Response(403, json={"error": {"message": "Organization must be verified. Verify organization."},
                                         "usage": {"input_tokens": 20}})

    install_transport(monkeypatch, respond)
    with pytest.raises(ImageGenerationOutcomeUnknown):
        asyncio.run(generate_image("prompt", "1024x1024", "gpt-image-2.5-flare"))
    assert len(posts) == 1
