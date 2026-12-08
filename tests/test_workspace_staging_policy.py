import asyncio
import json
import os
from uuid import uuid4

import httpx
import pytest
from redis.asyncio import Redis

from app.config import settings
from app.llm import openai_text, staging_policy as policy
from app.llm.provider_admission import provider_admission
from app.marketing_copilot.contracts import IntentKind
from app.marketing_copilot.interpreter import MarketingIntentInterpreter
from tests.test_copilot_application import intent_model


@pytest.fixture
def reviewed(monkeypatch):
    payload = {
        "model": "gpt-4o-mini", "input": [{"role": "user", "content": "Synthetic telescope shop fixture"}],
        "max_output_tokens": 700, "store": False,
    }
    monkeypatch.setattr(settings, "OPENAI_BASE_URL", policy.OFFICIAL_BASE)
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "unit-test-project-key")
    monkeypatch.setattr(settings, "TELEGRAM_BOT_TOKEN", "staging-disabled")
    monkeypatch.setattr(settings, "WEB_WORKSPACE_LIVE_SYNTHETIC_STAGING", True)
    monkeypatch.setattr(settings, "WEB_WORKSPACE_STAGING_MODELS", {"gpt-4o-mini"})
    monkeypatch.setattr(settings, "WEB_WORKSPACE_STAGING_PAYLOAD_SHA256", {policy.payload_digest(payload)})
    monkeypatch.setattr(settings, "WEB_WORKSPACE_SYNTHETIC_CONVERSATION_ENABLED", False)
    return payload


async def allowed_scope():
    return None


def validate(payload, url=f"{policy.OFFICIAL_BASE}/responses"):
    return policy.validate_staging_payload(url, payload, len(json.dumps(payload).encode()))


def test_rejects_non_workspace_or_unapproved_fixture(reviewed):
    with provider_admission(allowed_scope):
        with pytest.raises(policy.StagingProviderDenied):
            validate(reviewed)
    with provider_admission(allowed_scope, workspace=True):
        assert validate(reviewed) == "text"
        arbitrary = {**reviewed, "input": [{"role": "user", "content": "User submitted outside the test corpus"}]}
        with pytest.raises(policy.StagingProviderDenied, match="unapproved"):
            validate(arbitrary)


@pytest.mark.parametrize("endpoint", [
    "https://api.openai.com.evil.example/v1/responses", "http://api.openai.com/v1/responses",
    "https://api.openai.com:443/v1/responses", "https://api.openai.com/v1/responses?extra=1",
])
def test_rejects_non_allowlisted_endpoint(reviewed, endpoint):
    with provider_admission(allowed_scope, workspace=True):
        with pytest.raises(policy.StagingProviderDenied):
            validate(reviewed, endpoint)


def test_allowlisted_digest_does_not_override_shape_or_budget(reviewed, monkeypatch):
    wrong = {**reviewed, "metadata": {"session": "synthetic"}}
    monkeypatch.setattr(settings, "WEB_WORKSPACE_STAGING_PAYLOAD_SHA256", {policy.payload_digest(wrong)})
    with provider_admission(allowed_scope, workspace=True):
        with pytest.raises(policy.StagingProviderDenied):
            validate(wrong)
        with pytest.raises(policy.StagingProviderDenied):
            policy.validate_staging_payload(f"{policy.OFFICIAL_BASE}/responses", reviewed, policy.MAX_WIRE_BYTES + 1)


def test_transport_does_not_send_unreviewed_history(reviewed, monkeypatch):
    client_type = httpx.AsyncClient
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={})

    def client(**kwargs):
        assert kwargs["trust_env"] is False
        return client_type(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(openai_text.httpx, "AsyncClient", client)
    with provider_admission(allowed_scope, workspace=True):
        with pytest.raises(policy.StagingProviderDenied, match="unapproved"):
            asyncio.run(openai_text.chat(
                [{"role": "user", "content": "history from an unreviewed account"}],
                model=reviewed["model"],
            ))
    assert requests == []


def test_shared_redis_budget_latches_on_regional_rejection(reviewed, monkeypatch):
    redis_url = os.getenv("REDIS_TEST_URL")
    if not redis_url:
        pytest.skip("Disposable Redis required")
    key = f"test:w2-staging:{uuid4()}"
    monkeypatch.setattr(policy, "BUDGET_KEY", key)
    monkeypatch.setattr(settings, "REDIS_URL", redis_url)
    endpoint = f"{policy.OFFICIAL_BASE}/responses"

    async def execute():
        async with Redis.from_url(redis_url, decode_responses=True) as redis:
            try:
                with pytest.raises(policy.StagingProviderDenied):
                    await policy.reserve_staging_post(endpoint, reviewed, 1024)
                await redis.hset(key, mapping={"text": 2, "image": 1})
                calls = await asyncio.gather(
                    *(policy.reserve_staging_post(endpoint, reviewed, 1024) for _ in range(4)),
                    return_exceptions=True,
                )
                reservations = [value for value in calls if isinstance(value, str)]
                assert len(reservations) == 1
                await policy.record_staging_response(httpx.Response(200), reservations[0])
                reservation = await policy.reserve_staging_post(endpoint, reviewed, 1024)
                with pytest.raises(policy.StagingProviderDenied, match="region rejected"):
                    await policy.record_staging_response(httpx.Response(403, json={"error": {
                        "code": "unsupported_country_region_territory",
                    }}), reservation)
                assert await redis.hget(key, "blocked") == "1"
                assert await redis.hget(key, "text") == "0"
                assert await redis.hget(key, "image") == "1"
                with pytest.raises(policy.StagingProviderDenied):
                    await policy.reserve_staging_post(endpoint, reviewed, 1024)
            finally:
                await redis.delete(key)

    with provider_admission(allowed_scope, workspace=True):
        asyncio.run(execute())


@pytest.mark.parametrize("text,kind", [
    ("А второй вариант чем лучше?", IntentKind.CONVERSATION),
    ("Мне нравится начало, но концовку переделай", IntentKind.CONVERSATION),
    ("Сделай примерно то же самое, только для другой аудитории", IntentKind.CONVERSATION),
    ("Оставь первый и последний пункты", IntentKind.CONVERSATION),
    ("Какая часть этого плана самая дорогая?", IntentKind.CONVERSATION),
    ("Что изменится, если сократить бюджет вдвое?", IntentKind.CONVERSATION),
    ("Можешь объяснить проще?", IntentKind.CONVERSATION),
    ("Вернись к первоначальной идее", IntentKind.CONVERSATION),
    ("Полностью перестрой стратегию для другой аудитории", IntentKind.MARKETING_STRATEGY),
])
def test_interpreter_receives_workspace_hint_without_transmitting_history(text, kind):
    async def classify(**request):
        assert request["text"] == text
        assert "at least one authorized earlier reply" in request["instruction"]
        return await intent_model(kind)(**request)

    assert asyncio.run(MarketingIntentInterpreter(classify).interpret_request(
        text, has_workspace_history=True,
    )).intent.kind is kind
