"""Policy admission, native continuation and restored delivery identities."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest

from app.config import settings
from app.llm import spend_journal as j, staging_policy as staging
from app.llm.provider_admission import (
    ProviderDispatchPaused as Closed, native_derivation, native_digest, native_fixture, native_parent,
    provider_admission,
)
from app.schemas import ImageGenerateRequest
from tests.test_spend_journal import MODEL, OK, WIRE, post
from tests.test_workspace_staging_policy import reviewed


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "PROVIDER_TEXT_RATES_MICROUSD_PER_MILLION", {MODEL: (1, 1)})
    monkeypatch.setattr(settings, "PROVIDER_IMAGE_MAX_POST_MICROUSD", {MODEL: 20})
    rule = {"limit": [2, 0, 40], "stages": {s: ["text", MODEL, 1, 20] for s in ("main", "answer")}}
    images = {"limit": [0, 3, 60], "stages": {s: ["image", MODEL, 1, 20] for s in ("image", "image.2", "image.3")}}
    auth = j.provision(tmp_path / "runtime", {
        "series": j.digest("runtime"), "pricing": j.pricing(), "total": [10, 3, 200],
        "policies": {"workspace": rule, "telegram": rule, "image": images},
    })
    monkeypatch.setattr(settings, "PROVIDER_JOURNAL_PATH", auth.path)
    monkeypatch.setattr(settings, "PROVIDER_JOURNAL_PIN", auth.pin)
    monkeypatch.setattr(settings, "PROVIDER_RECOVERY_EPOCH", 1)
    return auth


def ok(request):
    return httpx.Response(200, json=OK)


def test_dynamic_scope_and_restart(runtime, monkeypatch):
    with pytest.raises(Closed):
        asyncio.run(post(ok))
    with j.runtime_operation("telegram", [1, "key"], ["original"]):
        for changed in (dict(WIRE, model="other"), dict(WIRE, max_output_tokens=90_000_000)):
            with pytest.raises(Closed):
                asyncio.run(post(ok, changed))
        with j.stage("unapproved"), pytest.raises(Closed):
            asyncio.run(post(ok))
        asyncio.run(post(ok, dict(WIRE, input=[{"role": "user", "content": uuid4().hex}])))
    updated = j.reconcile(runtime, None, j.digest("verified"))
    monkeypatch.setattr(settings, "PROVIDER_RECOVERY_EPOCH", updated.epoch)
    with j.runtime_operation("telegram", [1, "key"], ["original"]), pytest.raises(Closed):
        asyncio.run(post(ok))
    with j.runtime_operation("telegram", [1, "key"], ["changed"]), j.stage("answer"), pytest.raises(Closed):
        asyncio.run(post(ok))
    with j.runtime_operation("telegram", [1, "key"], ["original"]), j.stage("answer"):
        asyncio.run(post(ok))
    assert len(j.inspect(updated)) == 2


@pytest.mark.parametrize("unknown", [False, True])
def test_serialized_owners_keep_global_unknown_hold(runtime, unknown):
    sent = []

    async def send(request):
        sent.append(request.method)
        await asyncio.sleep(.075)
        return httpx.Response(503) if unknown else ok(request)

    async def attempt(i):
        with j.runtime_operation("telegram", [i, "request"], ["owner", i]):
            return await post(send)

    async def race():
        return await asyncio.gather(*(attempt(i) for i in range(5)), return_exceptions=True)

    outcomes = asyncio.run(race())
    assert len(sent) == len(j.inspect(runtime)) == (1 if unknown else 5)
    assert sum(isinstance(item, Closed) for item in outcomes) == (4 if unknown else 0)


def test_telegram_delivery_identity_survives_workspace_uuid_replacement(runtime):
    from app.services.workspace_execution import _workspace_identity
    from app.services.workspace_telegram_delegation import TelegramWorkspaceScope, TelegramDelegation

    scope = dict(owner_id=4, org_id=uuid4(), project_id=uuid4(), thread_id=uuid4(),
                 revision=1, membership_version=1, brand_version=1)
    grant = TelegramDelegation(resource_owner_id=3, author_id=4, telegram_actor_id=71, grant_version=uuid4(),
                               **{k: v for k, v in scope.items() if k not in ("owner_id", "revision")})
    db = SimpleNamespace(scalar=AsyncMock(return_value=23))

    async def deliver():
        msg = SimpleNamespace(id=uuid4(), input_json={"message": "test"})
        saved = TelegramWorkspaceScope(**scope, message_id=msg.id, request_key=str(uuid4()), delegation=grant)

        async def check():
            return await _workspace_identity(db, saved, msg)

        with provider_admission(check, workspace=True):
            await post(ok)

    asyncio.run(deliver())
    with pytest.raises(Closed):
        asyncio.run(deliver())
    with j.runtime_operation("telegram", ["telegram", 71, "tg:71:71:23"], ["text"]), pytest.raises(Closed):
        asyncio.run(post(ok))
    db.scalar.return_value = None
    with pytest.raises(Closed):
        asyncio.run(deliver())
    assert len(j.inspect(runtime)) == 1


def test_native_template_requires_current_parent_and_exact_slot(reviewed, monkeypatch):
    source = native_digest(1, "image", "lamp", ["auto", "auto", 1])
    image = ImageGenerateRequest(message="lamp", request_key="one")
    payload = {"model": "gpt-image-2.5-flare", "prompt": uuid4().hex, "quality": "low", "size": "auto"}
    template, _ = staging.native_template("image", payload)
    monkeypatch.setattr(settings, "WEB_WORKSPACE_STAGING_INPUT_SHA256", {source})
    monkeypatch.setattr(settings, "WEB_WORKSPACE_STAGING_MODELS", {payload["model"]})
    monkeypatch.setattr(settings, "WEB_WORKSPACE_STAGING_PAYLOAD_SHA256", {template})

    def validate(body):
        return staging.validate_staging_payload(staging.OFFICIAL_BASE + "/images/generations", body, 2048, stage="image")

    with native_fixture(1, image, "image", None):
        with pytest.raises(staging.StagingProviderDenied):
            validate(payload)
        native_parent("brief", uuid4().hex)
        native_derivation("brief", payload["prompt"])
        assert validate(payload) == "image"
        for changed in (dict(payload, prompt="other"), dict(payload, quality="high")):
            with pytest.raises(staging.StagingProviderDenied):
                validate(changed)
    with native_fixture(1, image, "image", None), pytest.raises(staging.StagingProviderDenied):
        validate(payload)


@pytest.mark.parametrize("slots,remaining", [(2, 3), (3, 2)])
def test_missing_image_slot_blocks_before_brief(runtime, monkeypatch, tmp_path, slots, remaining):
    monkeypatch.setattr(settings, "DEFAULT_IMAGE_MODEL", MODEL)
    stages = {"brief": ["text", MODEL, 1, 20]}
    stages.update({name: ["image", MODEL, 1, 20] for name in ("image", "image.2", "image.3")[:slots]})
    auth = j.provision(tmp_path / "limited", {
        "series": j.digest("limited"), "pricing": j.pricing(), "total": [1, remaining, 80],
        "policies": {"image": {"limit": [1, 3, 80], "stages": stages}},
    })
    monkeypatch.setattr(settings, "PROVIDER_JOURNAL_PATH", auth.path)
    monkeypatch.setattr(settings, "PROVIDER_JOURNAL_PIN", auth.pin)
    request = ImageGenerateRequest(request_key="new", message="new", variants=3)
    with native_fixture(71, request, "image", None), j.stage("brief"), pytest.raises(Closed):
        asyncio.run(post(ok))
    assert not j.inspect(auth)
    with native_fixture(71, request.model_copy(update={"variants": 2}), "image", None), j.stage("brief"):
        asyncio.run(post(ok))
    assert len(j.inspect(auth)) == 1


@pytest.mark.parametrize("image", [{}, {"variants": 3}])
def test_workspace_image_slots_checked_before_paid_brief(runtime, monkeypatch, tmp_path, image):
    from app.services.workspace_execution import WorkspaceScope, _workspace_identity

    monkeypatch.setattr(settings, "DEFAULT_IMAGE_MODEL", MODEL)
    stages = {"brief": ["text", MODEL, 1, 20]}
    if image:
        stages["image"] = ["image", MODEL, 1, 20]
    auth = j.provision(tmp_path / "workspace", {
        "series": j.digest("workspace"), "pricing": j.pricing(), "total": [1, 3, 80],
        "policies": {"workspace": {"limit": [1, 3, 80], "stages": stages}},
    })
    monkeypatch.setattr(settings, "PROVIDER_JOURNAL_PATH", auth.path)
    monkeypatch.setattr(settings, "PROVIDER_JOURNAL_PIN", auth.pin)
    scope = WorkspaceScope(owner_id=4, org_id=uuid4(), project_id=uuid4(), thread_id=uuid4(), message_id=uuid4(),
                           request_key="banner", revision=1, membership_version=1, brand_version=1)

    async def check():
        return await _workspace_identity(None, scope, SimpleNamespace(input_json={"message": "banner", "image": image}))

    with provider_admission(check, workspace=True), j.stage("brief"), pytest.raises(Closed):
        asyncio.run(post(ok))
    assert not j.inspect(auth)


def test_dynamic_image_slots_are_independent_and_not_retries(runtime):
    data = {"data": [{"b64_json": "YQ=="}]}
    with j.runtime_operation("image", [1, "key"], ["binding"]):
        for name in ("image", "image.2", "image.3"):
            with j.stage(name):
                ticket = asyncio.run(j.standard(uuid4().hex, "image", {"model": MODEL, "prompt": "new"}, "image"))
                asyncio.run(ticket.finish(httpx.Response(200, json=data), True))
                with pytest.raises(Closed):
                    asyncio.run(j.standard(uuid4().hex, "image", {"model": MODEL, "prompt": "new"}, "image"))
    assert [r["stage"] for r in j.inspect(runtime).values()] == ["image", "image.2", "image.3"]


def test_clarifications_identify_the_missing_observation():
    from app.marketing_copilot.application_contracts import Clarification
    from app.marketing_copilot.presentation import clarification_actions

    counts = Clarification("observed_metrics_incomplete", (("cohort_counts",),))
    cohort, = clarification_actions(counts, "Конверсия заявок в оплаты, за выходные нет данных.")
    days, = clarification_actions(counts, "CPL по 6 лидов в рабочий день")
    market, = clarification_actions(Clarification("module_blocked", (("market_research_source",),)), "Анализ рынка")
    assert "фактически" in cohort and "более ранним" in cohort and "%" not in cohort
    assert "рабочих дней" in days and "расход" not in days
    assert "интервью" in market and "периода" in market
