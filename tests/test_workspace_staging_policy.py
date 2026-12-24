import asyncio
import hashlib
import json
import os
from uuid import uuid4

import httpx
import pytest
from redis.asyncio import Redis

from app.config import settings
from app.llm import openai_images, openai_text, staging_policy as policy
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
    monkeypatch.setattr(settings, "DATABASE_URL", "postgresql+asyncpg://localhost/brenvio_w2_staging")
    monkeypatch.setattr(settings, "WEB_WORKSPACE_LIVE_SYNTHETIC_STAGING", True)
    monkeypatch.setattr(settings, "WEB_WORKSPACE_STAGING_TEXT_POST_LIMIT", 40)
    monkeypatch.setattr(settings, "WEB_WORKSPACE_STAGING_IMAGE_POST_LIMIT", 2)
    monkeypatch.setattr(settings, "WEB_WORKSPACE_STAGING_SPEND_LIMIT_MICROUSD", 10_000_000)
    monkeypatch.setattr(settings, "WEB_WORKSPACE_STAGING_MAX_POST_MICROUSD", {
        "gpt-4o-mini": 10, "gpt-image-2.5-flare": 100,
    })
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
                await redis.hset(key, mapping={"text": 40, "image": 1, "microusd": 20})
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
                assert await redis.hget(key, "text") == "38"
                assert await redis.hget(key, "microusd") == "0"
                assert await redis.hget(key, "image") == "1"
                with pytest.raises(policy.StagingProviderDenied):
                    await policy.reserve_staging_post(endpoint, reviewed, 1024)
            finally:
                await redis.delete(key)

    with provider_admission(allowed_scope, workspace=True):
        asyncio.run(execute())


def test_dynamic_transport_chains_unapproved_digests_and_accounts_for_all_posts(reviewed, monkeypatch, caplog, tmp_path):
    redis_url = os.getenv("REDIS_TEST_URL")
    if not redis_url:
        pytest.skip("Disposable Redis required")
    key = f"test:w2-staging:{uuid4()}"
    monkeypatch.setattr(policy, "BUDGET_KEY", key)
    monkeypatch.setattr(settings, "REDIS_URL", redis_url)
    monkeypatch.setattr(settings, "WEB_WORKSPACE_STAGING_MODELS", {"gpt-4o-mini", "gpt-image-2.5-flare"})
    monkeypatch.setattr(settings, "WEB_WORKSPACE_STAGING_PAYLOAD_SHA256", frozenset())
    digest = "a" * 64
    row = digest + ":"
    from app.llm import spend_journal as journal
    stages = {name: ["text", reviewed["model"], 1, 10] for name in
              ("interpretation", "planning", "generation", "qc", "verification", "mentor", "brief")}
    stages["image"] = ["image", "gpt-image-2.5-flare", 1, 100]
    auth = journal.provision(tmp_path / "ledger", {
        "series": "a"*64, "pricing": journal.pricing(), "total": [7, 1, 170],
        "operations": {digest: {"limit": [7, 1, 170], "stages": stages}},
    })
    monkeypatch.setattr(settings, "PROVIDER_JOURNAL_PATH", auth.path)
    monkeypatch.setattr(settings, "PROVIDER_JOURNAL_PIN", auth.pin)
    monkeypatch.setattr(settings, "PROVIDER_RECOVERY_EPOCH", 1)
    monkeypatch.setattr(settings, "WEB_WORKSPACE_STAGING_INPUT_SHA256", {digest})
    monkeypatch.setattr(settings, "WEB_WORKSPACE_STAGING_OPERATION_LIMITS", {digest: (7, 1, 170)})
    posts = []
    calls = 0

    async def recheck():
        nonlocal calls
        calls += 1
        return digest

    def send(request):
        posts.append(request)
        if request.url.path.endswith("/generations"):
            return httpx.Response(200, json={"data": [{"b64_json": "aW1hZ2U="}]})
        return httpx.Response(200, json={"status": "completed", "output_text": f"provider-derived-{len(posts)}",
                                         "usage": {"input_tokens": 40, "output_tokens": 12}})

    client = httpx.AsyncClient

    def mock_client(**options):
        assert options["trust_env"] is False
        return client(transport=httpx.MockTransport(send), **options)

    monkeypatch.setattr(openai_text.httpx, "AsyncClient", mock_client)
    caplog.set_level("INFO", logger=policy.__name__)

    async def execute():
        async with Redis.from_url(redis_url, decode_responses=True) as redis:
            try:
                await redis.hset(key, mapping={
                    "operations": 1, "text": 20, "image": 2, "microusd": 170,
                    row+"text": 7, row+"image": 1, row+"microusd": 170,
                })
                last = "approved synthetic scenario"
                with provider_admission(recheck, workspace=True, synthetic=True):
                    for step in ("interpretation", "planning", "generation", "qc", "verification",
                                 "mentor", "brief"):
                        with journal.stage(step):
                            last, _ = await openai_text.chat(
                                [{"role": "user", "content": f"{step}: {last}"}],
                                model=reviewed["model"], response_format={"type": "json_object"},
                            )
                    image = await openai_images.generate_image(last, "1024x1024", "gpt-image-2.5-flare", user="internal-id")
                    assert image == b"image"
                    with pytest.raises(policy.StagingProviderDenied, match="exhausted"):
                        await openai_text.chat([{"role": "user", "content": last}], model=reviewed["model"])
                assert await redis.hgetall(key) == {
                    "operations": "1", "text": "13", "image": "1", "microusd": "0",
                    row+"text": "0", row+"image": "0", row+"microusd": "0",
                }
            finally:
                await redis.delete(key)

    asyncio.run(execute())
    assert len(posts) == 8 and calls >= 3 * len(posts)
    for index, request in enumerate(posts):
        payload = json.loads(request.content)
        assert f"wire_sha256={hashlib.sha256(request.content).hexdigest()}" in caplog.text
        if index < 7:
            assert payload["store"] is False
            if index > 0:
                assert f"provider-derived-{index}" in payload["input"][0]["content"]
        else:
            assert payload["prompt"] == "provider-derived-7" and "user" not in payload


def test_dynamic_callback_can_deny_before_reservation(reviewed, monkeypatch):
    async def denied():
        raise PermissionError("revoked")

    def unexpected(*args, **kwargs):
        pytest.fail("A revoked grant must not touch the ledger")

    monkeypatch.setattr(policy.Redis, "from_url", unexpected)
    with provider_admission(denied, workspace=True, synthetic=True):
        with pytest.raises(PermissionError, match="revoked"):
            asyncio.run(policy.reserve_staging_post(f"{policy.OFFICIAL_BASE}/responses", reviewed, 1024))


def test_unresolved_transport_reservation_remains_charged(reviewed, monkeypatch):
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
                await redis.hset(key, mapping={"text": 4, "image": 1, "microusd": 30})
                reservation = await policy.reserve_staging_post(endpoint, reviewed, 1024)
                await policy.record_staging_response(httpx.Response(429), "unrelated-reservation")
                with pytest.raises(policy.StagingProviderDenied):
                    await policy.reserve_staging_post(endpoint, reviewed, 1024)
                assert await redis.hgetall(key) == {
                    "text": "3", "image": "1", "microusd": "20", "in_flight": reservation,
                }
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


def test_live_compiled_module_can_dispatch_a_bounded_expert_core(reviewed, monkeypatch):
    from app.module_execution.executors.positioning import PositioningExecutor
    from app.services.expert_instruction_composer import ExpertInstructionComposer

    model = settings.DEFAULT_TEXT_MODEL_HARD
    monkeypatch.setattr(settings, "WEB_WORKSPACE_STAGING_MODELS", {model})
    instruction = ExpertInstructionComposer().compose(PositioningExecutor.instruction).rendered_text
    payload = {
        **reviewed,
        "model": model,
        "input": [{"role": "system", "content": instruction}, *reviewed["input"]],
        "max_output_tokens": policy.MAX_OUTPUT_TOKENS,
        "text": {"format": {
            "type": "json_schema", "name": "module_output", "strict": True,
            "schema": {"type": "object", "properties": {}, "additionalProperties": False},
        }},
    }
    endpoint = f"{policy.OFFICIAL_BASE}/responses"
    body = httpx.Request("POST", endpoint, json=payload).content
    assert len(body) > policy.MAX_WIRE_BYTES

    with provider_admission(allowed_scope, workspace=True):
        with pytest.raises(policy.StagingProviderDenied):
            policy.validate_staging_payload(endpoint, payload, len(body))

    with provider_admission(allowed_scope, workspace=True, synthetic=True):
        assert policy.validate_staging_payload(endpoint, payload, len(body)) == "text"
        # Downstream modules include sources and accepted upstream work in the user packet.
        payload["input"][-1] = {
            "role": "user", "content": reviewed["input"][-1]["content"] + "x" * (145_000 - len(body)),
        }
        downstream_body = httpx.Request("POST", endpoint, json=payload).content
        assert len(downstream_body) == 145_000
        assert policy.validate_staging_payload(endpoint, payload, len(downstream_body)) == "text"
        with pytest.raises(policy.StagingProviderDenied):
            policy.validate_staging_payload(endpoint, payload, policy.MAX_COMPILED_WIRE_BYTES + 1)
        payload["text"]["format"]["name"] = "ordinary_chat"
        with pytest.raises(policy.StagingProviderDenied):
            policy.validate_staging_payload(endpoint, payload, len(body))


def test_market_reasoning_profile_can_dispatch_reviewed_staging_request(reviewed, monkeypatch):
    from app.model_generation_policy import ModuleOutputBudget
    from app.module_execution.executors.market_analysis import MarketAnalysisExecutor
    from app.orchestration_runtime.model_adapter import production_model_call
    from app.services.expert_instruction_composer import ExpertInstructionComposer

    model = "gpt-6-luna"
    monkeypatch.setattr(settings, "DEFAULT_TEXT_MODEL_HARD", model)
    monkeypatch.setattr(settings, "GPT6_LUNA_MARKET_REASONING_EFFORT", "medium")
    monkeypatch.setattr(settings, "WEB_WORKSPACE_STAGING_MODELS", {model})
    client_type = httpx.AsyncClient
    dispatched = []

    def handler(request):
        dispatched.append(json.loads(request.content))
        return httpx.Response(200, json={
            "status": "completed", "output": [
                {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "{}"}]},
            ],
        })

    async def reserve(url, payload, wire_size, **kwargs):
        kwargs.pop("call_id")
        kwargs.pop("stage")
        assert policy.validate_staging_payload(url, payload, wire_size, **kwargs) == "text"
        return "synthetic-reservation", None

    async def record(response, reservation):
        assert response.status_code == 200 and reservation == "synthetic-reservation"

    monkeypatch.setattr(openai_text.httpx, "AsyncClient",
                        lambda **kwargs: client_type(transport=httpx.MockTransport(handler), **kwargs))
    monkeypatch.setattr(openai_text, "reserve_staging_post", reserve)
    monkeypatch.setattr(openai_text, "record_staging_response", record)
    instruction = ExpertInstructionComposer().compose(MarketAnalysisExecutor.instruction).rendered_text
    schema = {"type": "object", "properties": {}, "additionalProperties": False}

    with provider_admission(allowed_scope, workspace=True, synthetic=True):
        assert asyncio.run(production_model_call(instruction=instruction, text="Synthetic market observations",
                                                 response_schema=schema,
                                                 output_budget=ModuleOutputBudget.MARKET_ANALYSIS)) == "{}"
        payload = dispatched[0]
        assert payload["reasoning"] == {"effort": "medium"}
        with pytest.raises(policy.StagingProviderDenied, match="text settings"):
            validate(payload)
        with pytest.raises(policy.StagingProviderDenied, match="text settings"):
            policy.validate_staging_payload(
                f"{policy.OFFICIAL_BASE}/responses",
                {**payload, "reasoning": {"effort": "high"}},
                len(json.dumps(payload).encode()), output_budget=ModuleOutputBudget.MARKET_ANALYSIS,
            )
    assert len(dispatched) == 1


def test_staging_bounds_the_independent_positioning_verifier_like_a_compiled_module(reviewed, monkeypatch):
    from app.model_generation_policy import ModuleOutputBudget, module_output_tokens
    from app.orchestration_runtime.claim_verification import VERIFIER_INSTRUCTION

    model = settings.DEFAULT_TEXT_MODEL_HARD
    monkeypatch.setattr(settings, "WEB_WORKSPACE_STAGING_MODELS", {model})
    payload = {
        **reviewed, "model": model, "reasoning": {"effort": "low"},
        "max_output_tokens": module_output_tokens(ModuleOutputBudget.POSITIONING_VERIFICATION),
        "input": [{"role": "system", "content": VERIFIER_INSTRUCTION},
                  {"role": "user", "content": "Synthetic approved draft. " + "x" * 70_000}],
        "text": {"format": {"type": "json_schema", "name": "module_output", "strict": True,
                             "schema": {"type": "object", "properties": {}, "additionalProperties": False}}},
    }
    endpoint = f"{policy.OFFICIAL_BASE}/responses"
    body = httpx.Request("POST", endpoint, json=payload).content
    budget = ModuleOutputBudget.POSITIONING_VERIFICATION
    assert len(body) > policy.MAX_WIRE_BYTES

    with provider_admission(allowed_scope, workspace=True):
        with pytest.raises(policy.StagingProviderDenied, match="byte limit"):
            policy.validate_staging_payload(endpoint, payload, len(body), output_budget=budget)
    with provider_admission(allowed_scope, workspace=True, synthetic=True):
        with pytest.raises(policy.StagingProviderDenied, match="byte limit"):
            policy.validate_staging_payload(endpoint, payload, len(body))
        assert policy.validate_staging_payload(endpoint, payload, len(body), output_budget=budget) == "text"
        with pytest.raises(policy.StagingProviderDenied, match="byte limit"):
            policy.validate_staging_payload(endpoint, payload, policy.MAX_COMPILED_WIRE_BYTES + 1,
                                            output_budget=budget)


def test_staging_full_strategy_packet_requires_standard_pricing_and_a_matching_reservation(reviewed, monkeypatch):
    from app.model_generation_policy import ModuleOutputBudget

    model = "gpt-6-luna"
    monkeypatch.setattr(settings, "DEFAULT_TEXT_MODEL_HARD", model)
    monkeypatch.setattr(settings, "WEB_WORKSPACE_STAGING_MODELS", {model})
    payload = {
        **reviewed, "model": model, "max_output_tokens": 16_000,
        "input": [{"role": "system", "content": "<!-- EXPERT_CORE:1.0.0 -->"},
                  {"role": "user", "content": "Synthetic approved graph. " + "x" * 196_000}],
        "text": {"format": {"type": "json_schema", "name": "module_output", "strict": True,
                             "schema": {"type": "object", "properties": {}, "additionalProperties": False}}},
        "service_tier": "default",
    }
    endpoint = f"{policy.OFFICIAL_BASE}/responses"
    body = httpx.Request("POST", endpoint, json=payload).content
    cmo = ModuleOutputBudget.VIRTUAL_CMO
    with provider_admission(allowed_scope, workspace=True, synthetic=True):
        monkeypatch.setattr(settings, "WEB_WORKSPACE_STAGING_MAX_POST_MICROUSD", {model: 32_000})
        with pytest.raises(policy.StagingProviderDenied):
            policy.validate_staging_payload(endpoint, payload, len(body), output_budget=cmo)
        monkeypatch.setattr(settings, "WEB_WORKSPACE_STAGING_MAX_POST_MICROUSD", {model: 38_000})
        for tier in ("priority", "auto"):
            with pytest.raises(policy.StagingProviderDenied):
                policy.validate_staging_payload(endpoint, {**payload, "service_tier": tier}, len(body),
                                                output_budget=cmo)
        with pytest.raises(policy.StagingProviderDenied):
            policy.validate_staging_payload(endpoint, payload, len(body), output_budget=ModuleOutputBudget.MARKET_ANALYSIS)
        assert policy.validate_staging_payload(endpoint, payload, len(body), output_budget=cmo) == "text"
        with pytest.raises(policy.StagingProviderDenied):
            policy.validate_staging_payload(endpoint, payload, 200_001, output_budget=cmo)

@pytest.mark.parametrize("slots, money", [(1, 10), (2, 9), (0, 100)])
def test_staging_final_admission_and_exhaustion(reviewed, monkeypatch, slots, money):
    url = os.getenv("REDIS_TEST_URL")
    if not url:
        pytest.skip("Disposable Redis required")
    key = f"test:budget:{uuid4()}"
    monkeypatch.setattr(policy, "BUDGET_KEY", key)
    monkeypatch.setattr(settings, "REDIS_URL", url)

    async def run():
        async with Redis.from_url(url, decode_responses=True) as db:
            try:
                await db.hset(key, mapping={"text": slots, "image": 0, "microusd": money})
                calls = 0

                async def check():
                    nonlocal calls
                    calls += 1
                    if calls == 3:
                        from app.llm.provider_admission import ProviderDispatchPaused
                        raise ProviderDispatchPaused()

                with provider_admission(check, workspace=True):
                    async with httpx.AsyncClient(transport=httpx.MockTransport(
                        lambda _: pytest.fail("No network permitted")
                    )) as client:
                        from app.llm.provider_admission import ProviderDispatchPaused
                        with pytest.raises((policy.StagingProviderDenied, ProviderDispatchPaused)) as refused:
                            await openai_text._post_response(client, policy.OFFICIAL_BASE + "/responses",
                                headers={}, payload=reviewed, single_attempt=True)
                        if slots == 1:
                            assert isinstance(refused.value, ProviderDispatchPaused)
                        else:
                            assert isinstance(refused.value, policy.StagingBudgetExhausted)
                        assert await db.hgetall(key) == {"text": str(slots), "image": "0", "microusd": str(money)}
            finally:
                await db.delete(key)

    asyncio.run(run())


@pytest.mark.parametrize("paused", [True, False])
def test_workspace_qc_budget_refusal_cannot_publish_the_draft(monkeypatch, paused):
    from app.llm.provider_admission import ProviderDispatchPaused
    from unittest.mock import AsyncMock
    from app.services import chat_response_service as chat
    from app.services import qc_shortener

    monkeypatch.setattr(chat, "generate_assistant_reply", AsyncMock(return_value={"reply": "Draft"}))
    model = AsyncMock(side_effect=ProviderDispatchPaused() if paused else policy.StagingBudgetExhausted("limit"))
    monkeypatch.setattr(qc_shortener, "openai_chat", model)
    result = asyncio.run(chat.ChatResponseService().generate("Help", "", {}, [], workspace_dialogue=True))
    assert not result["reply"]
    model.assert_awaited_once()


@pytest.mark.parametrize("cancel", [True, False])
def test_staging_redis_loss_after_response_preserves_usage(reviewed, monkeypatch, caplog, cancel):
    from unittest.mock import AsyncMock, Mock
    from app.llm.usage_observer import observe_usage
    from redis.exceptions import ConnectionError

    reserve = AsyncMock(return_value=("local-reservation", None))
    monkeypatch.setattr(openai_text, "reserve_staging_post", reserve)
    monkeypatch.setattr(policy.Redis, "from_url", Mock(side_effect=asyncio.CancelledError() if cancel else ConnectionError()))
    body = {"status": "completed", "output_text": "ok", "usage": {"input_tokens": 2, "output_tokens": 1}}
    send = Mock(return_value=httpx.Response(200, json=body))
    started, finished = AsyncMock(), AsyncMock()

    async def run():
        with provider_admission(allowed_scope, workspace=True), observe_usage((started, finished)):
            async with httpx.AsyncClient(transport=httpx.MockTransport(send)) as client:
                response = await openai_text._post_response(client, policy.OFFICIAL_BASE + "/responses",
                    headers={}, payload=reviewed, single_attempt=True)
                assert response.json() == body

    if cancel:
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(run())
    else:
        asyncio.run(run())
    send.assert_called_once()
    finished.assert_awaited_once_with(started.await_args.args[0], 200, body, True, "success")
    if not cancel:
        assert "receipt write unconfirmed" in caplog.text


@pytest.mark.parametrize("outcome", [200, 408, 503, "scope_changed", "unit_overrun"])
def test_operation_and_wallet_are_charged_together(reviewed, monkeypatch, outcome):
    url = os.getenv("REDIS_TEST_URL")
    if not url:
        pytest.skip("Disposable Redis required")
    key = f"test:w118:{uuid4()}"
    digest = "a" * 64
    monkeypatch.setattr(policy, "BUDGET_KEY", key)
    monkeypatch.setattr(settings, "REDIS_URL", url)
    monkeypatch.setattr(settings, "WEB_WORKSPACE_STAGING_INPUT_SHA256", {digest})
    monkeypatch.setattr(settings, "WEB_WORKSPACE_STAGING_OPERATION_LIMITS", {digest: (1, 1, 1250000)})
    if outcome == "unit_overrun":
        monkeypatch.setattr(settings, "WEB_WORKSPACE_STAGING_MAX_POST_MICROUSD", {"gpt-4o-mini": 250001})

    async def exercise():
        row = digest + ":"
        initial = {"operations": 1, "text": 4, "image": 1, "microusd": 2000000,
                   row+"text": 1, row+"image": 1, row+"microusd": 1250000}
        checks = 0

        async def authorize():
            nonlocal checks
            checks += 1
            return "b" * 64 if outcome == "scope_changed" and checks > 1 else digest

        async def reserve():
            return await policy.reserve_staging_post(policy.OFFICIAL_BASE + "/responses", reviewed, 1024)

        async with Redis.from_url(url, decode_responses=True) as db:
            try:
                await db.hset(key, mapping=initial)
                with provider_admission(authorize, workspace=True, synthetic=True):
                    if outcome in ("scope_changed", "unit_overrun"):
                        with pytest.raises(policy.StagingProviderDenied):
                            await reserve()
                        assert await db.hgetall(key) == {k: str(v) for k, v in initial.items()}
                        return
                    reservation = await reserve()
                    await policy.record_staging_response(httpx.Response(outcome), reservation)
                    with pytest.raises(policy.StagingProviderDenied):
                        await reserve()
                    state = await db.hgetall(key)
                    assert ("in_flight" in state) == (outcome != 200)
                    for field in ("text", "microusd"):
                        for prefix in ("", row):
                            assert int(state[prefix+field]) == initial[prefix+field] - (1 if field == "text" else 10)
            finally:
                await db.delete(key)

    asyncio.run(exercise())


@pytest.mark.parametrize("synthetic,digest", [(True, None), (True, "a" * 64), (False, "a" * 64)])
def test_dynamic_staging_requires_both_budgets_even_if_payload_is_approved(reviewed, monkeypatch, synthetic, digest):
    monkeypatch.setattr(settings, "WEB_WORKSPACE_STAGING_OPERATION_LIMITS", None)
    monkeypatch.setattr(settings, "WEB_WORKSPACE_STAGING_INPUT_SHA256", {"a" * 64})
    monkeypatch.setattr(policy.Redis, "from_url", lambda *a, **kw: pytest.fail("aggregate-only reservation"))

    async def authorize():
        return digest

    with provider_admission(authorize, workspace=True, synthetic=synthetic), pytest.raises(policy.StagingProviderDenied):
        asyncio.run(policy.reserve_staging_post(f"{policy.OFFICIAL_BASE}/responses", reviewed, 256))
