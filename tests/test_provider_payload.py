import asyncio

import pytest
from pydantic import SecretStr

from app.config import settings
from app.llm.openai_images import generate_image
from app.llm.openai_text import chat
from app.llm.provider_payload import ProviderPayloadRejected, reject_service_credentials
from tests.test_graph_model_adapter import install_transport


def test_provider_guard_detects_nested_credentials_in_structured_payload(monkeypatch):
    canary = "synthetic-provider-key-material"
    monkeypatch.setattr(settings, "OPENAI_API_KEY", canary)
    with pytest.raises(ProviderPayloadRejected) as caught:
        reject_service_credentials({"input": [{"content": [{"text": f"send {canary}"}]}]})
    assert canary not in str(caught.value)
    reject_service_credentials({"input": [{"content": [{"text": "ordinary generator input"}]}]})


def test_text_and_image_stop_before_dispatch_when_input_contains_credentials(monkeypatch):
    canary = "synthetic-configuration-secret"
    monkeypatch.setattr(settings, "WEB_CSRF_SECRET", SecretStr(canary))
    install_transport(monkeypatch, lambda _request: pytest.fail("Provider transport should never receive the secret"))

    async def run():
        with pytest.raises(ProviderPayloadRejected):
            await chat([{"role": "user", "content": canary}], "fixture-model")
        with pytest.raises(ProviderPayloadRejected):
            await generate_image(canary, "1024x1024", "gpt-image-1")

    asyncio.run(run())


def test_guard_screens_each_checkpoint_key_during_rotation(monkeypatch):
    import base64
    import json
    import os

    keys = {name: base64.b64encode(os.urandom(32)).decode() for name in ("active", "reader")}
    monkeypatch.setattr(settings, "GRAPH_CHECKPOINT_KEYS", SecretStr(json.dumps(keys)))
    for value in keys.values():
        with pytest.raises(ProviderPayloadRejected) as caught:
            reject_service_credentials({"input": [{"content": "prefix " + value}]})
        assert value not in str(caught.value)
    reject_service_credentials({"input": [{"content": "active reader"}]})
