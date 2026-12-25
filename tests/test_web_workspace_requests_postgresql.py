"""Browser-authenticated request execution against real PostgreSQL and Redis."""
import asyncio
import json
import os
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import httpx
import pytest
from redis.asyncio import Redis
from sqlalchemy import delete, func, select, update

from app.config import settings
from app.db import get_session
from app.main import app
from app.marketing_copilot.api_errors import ExecutionInvalid
from app.marketing_copilot.contracts import IntentKind
from app.marketing_copilot.execution_store import WORKSPACE_RECEIPT
from app.marketing_copilot.production import build_production_copilot_api
from app.models import (MarketingRun, Membership, Organization, Project, ProjectBrand, User, WorkspaceMessage,
                        WorkspaceResultSnapshot)
from app.services import assistant_core, project_onboarding, qc_shortener, web_auth
from app.services import workspace_requests
from app.services.workspace_execution import WorkspaceScope, brand_fields, has_synthetic_record, synthetic_input_digest
from app.services.workspace_dialogue import MAX_CONTEXT_BYTES, synthetic_dialogue_enabled
from app.web_security import SESSION
from app.workflows.queue import GRAPH_WAKEUP_KEY, RedisWakeups
from tests.postgresql_support import mvp_database
from tests.test_recovery_read_postgresql import recovery_mode
from tests.test_dynamic_spend import runtime
from tests.test_copilot_api_postgresql import CONTEXT
from tests.test_copilot_application import intent_model
from tests.test_module_executors import FakeModel, analyzer
from tests.test_strategy_builder import StrategyModel
from tests.test_strategy_builder_postgresql import drain
from tests.test_web_session_http import ORIGIN, client, configured


@pytest.mark.parametrize("kind", [
    "direct", "local_after_pause", "module_rejection", "graph", "ambiguous", "continuation", "remove_pending", "dialogue", "rejected", "provider_invalid",
    "authenticated_dialogue", "live_graph", "graph_revoke_after_answer", "graph_revoke_after_timeout",
    "queue_resume", "queue_cancel", "queue_budget", "queue_paused", "graph_timeout", "graph_bad_output", "graph_reserved", "graph_disconnect",
])
def test_workspace_execution_replay_and_isolation(mvp_database, configured, monkeypatch, kind, tmp_path, request):
    if kind.startswith("queue_") or kind == "authenticated_dialogue":
        authority = request.getfixturevalue("runtime")
    url = os.getenv("REDIS_TEST_URL")
    if not url:
        pytest.skip("REDIS_TEST_URL is required for the Redis/worker test")

    async def database():
        async with mvp_database() as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_session, database)
    monkeypatch.setattr(settings, "WEB_WORKSPACE_ENABLED", True)
    monkeypatch.setattr(settings, "COPILOT_EXPERIMENTS_ENABLED", False)
    revoke_after_call = kind in {"graph_revoke_after_answer", "graph_revoke_after_timeout"}
    wire_failure = kind in {"graph_timeout", "graph_bad_output", "graph_reserved", "graph_disconnect"}
    graph_case = kind in {"graph", "live_graph"} or revoke_after_call or wire_failure
    live = kind == "live_graph"
    if live:
        monkeypatch.setattr(settings, "WEB_WORKSPACE_LIVE_SYNTHETIC_STAGING", True)
    authenticated = kind == "authenticated_dialogue"
    if authenticated:
        kind = "dialogue"
        monkeypatch.setattr(settings, "WEB_WORKSPACE_AUTHENTICATED_DIALOGUE_ENABLED", True)
        monkeypatch.setattr(settings, "PROVIDER_SPEND_GUARD_ENABLED", True)
        assert not synthetic_dialogue_enabled()
    elif kind in {"dialogue", "rejected", "provider_invalid"}:
        monkeypatch.setattr(settings, "WEB_WORKSPACE_SYNTHETIC_CONVERSATION_ENABLED", True)
        monkeypatch.setattr(settings, "OPENAI_BASE_URL", "https://api.openai.com/v1")
        monkeypatch.setattr(settings, "OPENAI_API_KEY", "w2-synthetic-offline")
        monkeypatch.setattr(settings, "DATABASE_URL", "postgresql+asyncpg://localhost/smm_mvp_test_w2_dialogue")
        assert not synthetic_dialogue_enabled()
        monkeypatch.setattr(settings, "OPENAI_BASE_URL", "http://127.0.0.1:8090/v1")
        assert synthetic_dialogue_enabled()

    async def login(db, browser, uid):
        grant = await web_auth.rotate_session(db, uid, None, "email")
        browser.headers["Origin"] = ORIGIN
        browser.cookies.set(SESSION, grant.secret, domain="browser.test", path="/")

    async def run():
        redis = RedisWakeups(Redis.from_url(url, decode_responses=True), key=GRAPH_WAKEUP_KEY)
        intent = IntentKind.MARKETING_STRATEGY if graph_case else {
            "continuation": IntentKind.POST_GENERATION,
            "dialogue": IntentKind.CONVERSATION, "rejected": IntentKind.CONVERSATION,
            "provider_invalid": IntentKind.CONVERSATION,
        }.get(kind, IntentKind.LEAD_FUNNEL_CALCULATION)
        interpreter = AsyncMock(side_effect=httpx.ReadTimeout("UNSAFE_PROVIDER_DETAILS") if kind == "ambiguous" else intent_model(intent))
        modules = FakeModel() if kind == "continuation" else StrategyModel(use_parents=True)
        if wire_failure:
            from app.orchestration_runtime.model_adapter import production_model_call
            from app.llm import monetary_guard, spend_journal as journal
            from app.models import ProviderSpendBudget, ProviderSpendReservation
            from tests.test_provider_spend_postgresql import set_envelope

            modules = production_model_call
            sends = []

            async def adapter(self, request):
                assert request.method == "POST"
                sends.append(1)
                if kind == "graph_disconnect":
                    raise httpx.ReadError("PRIVATE", request=request)
                if kind != "graph_bad_output":
                    raise httpx.ReadTimeout("PRIVATE", request=request)
                return httpx.Response(200, json={"status": "completed", "output_text": "{}",
                                                 "usage": {"input_tokens": 23, "output_tokens": 19}})

            # Keep both real accounting paths active across the intercepted POST.
            model = settings.DEFAULT_TEXT_MODEL_HARD
            monkeypatch.setattr(monetary_guard, "AsyncSessionLocal", mvp_database)
            monkeypatch.setattr(settings, "PROVIDER_SPEND_GUARD_ENABLED", True)
            monkeypatch.setattr(settings, "PROVIDER_TEXT_RATES_MICROUSD_PER_MILLION",
                                {model: (1_000_000, 1_000_000)})
            limit = [1, 0, 1_000_000]
            stages = {f"module.{name}": ["text", model, 1, limit[2]]
                      for name in ("POSITIONING", "COMPETITOR_ANALYSIS", "MARKET_ANALYSIS")}
            wire_authority = journal.provision(tmp_path / "wire", {
                "series": journal.digest(kind), "pricing": journal.pricing(), "total": limit,
                "policies": {"workspace": {"limit": limit, "stages": stages}},
            })
            monkeypatch.setattr(settings, "PROVIDER_JOURNAL_PATH", wire_authority.path)
            monkeypatch.setattr(settings, "PROVIDER_JOURNAL_PIN", wire_authority.pin)
            monkeypatch.setattr(settings, "PROVIDER_RECOVERY_EPOCH", 1)
            await set_envelope(mvp_database, limit[2])

            async def accounting():
                entries = journal.inspect(wire_authority)
                async with mvp_database() as db:
                    budget = await db.get(ProviderSpendBudget, 1)
                    reservation, = (await db.scalars(select(ProviderSpendReservation))).all()
                    entry, = entries.values()
                    assert UUID(entry["call"]) == reservation.call_id
                    if kind == "graph_bad_output":
                        assert entry["state"] == "confirmed"
                        assert budget.charged_microusd == reservation.charged_microusd == 42
                        assert budget.held_microusd == 0
                    else:
                        assert entry["state"] == "unknown"
                        assert reservation.charged_microusd is None and budget.charged_microusd == 0
                        assert budget.held_microusd == reservation.max_microusd > 0
                    return entries, budget.held_microusd, budget.charged_microusd, budget.blocked

            monkeypatch.setattr(settings, "RESPONSES_WORKFLOW_GOVERNANCE_ENABLED", True)
            monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", adapter)
        mentor_model = AsyncMock(return_value=json.dumps({
            "focus": "verification", "paragraphs": ["Проверьте качество заявок."],
            "source_sections": ["verification"], "unknowns": [],
        }))

        def composition():
            return build_production_copilot_api(sessions=mvp_database, queue=redis, intent_model=interpreter,
                                                module_model=modules, analyzer=analyzer(), mentor_model=mentor_model)

        async def check_revoked_receipt(owner, second_device, uid, mentor, question):
            questions = mentor + "/questions"
            receipt_path = questions + "/" + question["request_key"]
            uncertain = kind == "graph_revoke_after_timeout"
            if uncertain:
                mentor_model.side_effect = httpx.ReadTimeout("model outcome unknown")

            async def set_revoked(value):
                async with mvp_database.begin() as db:
                    await db.execute(update(Membership).where(
                        Membership.org_id == org, Membership.user_id == uid,
                    ).values(revoked_at=func.now() if value else None))

            # Change access after the actual durable write, before HTTP disclosure.
            service = app.state.copilot_api.mentor
            finish = service._finish_question

            async def revoke_after_finish(*args, **kwargs):
                await finish(*args, **kwargs)
                await set_revoked(True)

            with monkeypatch.context() as patch:
                patch.setattr(service, "_finish_question", revoke_after_finish)
                response = await owner.post(questions, json=question)
            assert response.status_code == (503 if uncertain else 404)
            assert response.json()["code"] == ("temporarily_unavailable" if uncertain else "not_found")
            assert "answer" not in response.json()
            assert (await second_device.get(receipt_path)).status_code == 404

            await set_revoked(False)
            app.state.copilot_api = composition()
            receipt = await second_device.get(receipt_path)
            turns = (await second_device.get(questions)).json()["history"]["turns"]
            if uncertain:
                replay = await owner.post(questions, json=question)
                for result in (receipt, replay):
                    assert result.status_code == 503 and result.json()["code"] == "temporarily_unavailable"
                assert not turns
            else:
                assert receipt.status_code == 200 and len(turns) == 1
                assert receipt.json()["request_key"] == turns[0]["request_key"] == question["request_key"]
                assert receipt.json()["answer"] == turns[0]["answer"]
            mentor_model.assert_awaited_once()

        org, project = uuid4(), uuid4()
        try:
            await redis.client.delete(redis.key)
            async with client() as owner, client() as second_device, client() as viewer, client() as stranger:
                async with mvp_database.begin() as db:
                    users = [User(first_name=name) for name in ("Author", "Viewer", "Foreign")]
                    db.add_all(users)
                    await db.flush()
                    uid, viewer_uid, foreign_uid = [user.id for user in users]
                    assert users[0].telegram_id is None
                    await project_onboarding.initialize(db, uid)
                    db.add(Organization(id=org, kind="team", name="Execution"))
                    await db.flush()
                    db.add_all([Membership(org_id=org, user_id=uid, role="editor"),
                                Membership(org_id=org, user_id=viewer_uid, role="editor" if kind == "dialogue" else "viewer")])
                    db.add(Project(id=project, org_id=org, name="Workspace", created_by=uid))
                    await db.flush()
                    db.add(ProjectBrand(project_id=project, org_id=org, brand_name="Clinic",
                                        product_description="Scheduling software", goals=["Grow qualified demand"],
                                        audience="Clinic managers" if kind == "continuation" else None))
                    for browser, browser_uid in ((owner, uid), (second_device, uid), (viewer, viewer_uid), (stranger, foreign_uid)):
                        await login(db, browser, browser_uid)
                for browser in (owner, second_device, viewer, stranger):
                    csrf = await browser.get("/v2/auth/csrf")
                    assert csrf.status_code == 200
                    browser.headers["X-CSRF-Token"] = csrf.json()["csrf_token"]
                me = await owner.get("/v2/me")
                assert me.status_code == 200, me.text
                features = me.json()["features"]
                assert features["copilot_requests"] and features["mentor"]
                monkeypatch.setitem(app.state._state, "copilot_api", composition())
                created = await owner.post(f"/v2/projects/{project}/threads", json={"kind": "copilot"})
                assert created.status_code == 201 and created.json()["permissions"]["can_submit"], created.text
                thread = created.json()["id"]
                path = f"/v2/threads/{thread}/messages"
                key = "w-01939f6c-8a10-7c3e-9b1a-4d5e6f708192"
                if kind == "local_after_pause":
                    original = interpreter.side_effect

                    async def pause_after_intent(**kwargs):
                        result = await original(**kwargs)
                        monkeypatch.setattr(settings, "PROVIDER_DISPATCH_ENABLED", False)
                        return result

                    interpreter.side_effect = pause_after_intent
                if kind == "module_rejection":
                    from app.module_execution.executors.common import SemanticRule, StatementSemanticsError
                    from app.module_registry import ModuleId
                    error = StatementSemanticsError(SemanticRule.OBSERVATION_SUPPORT_REQUIRED)
                    error.module_id = ModuleId.MARKET_ANALYSIS
                    failed = AsyncMock(side_effect=error)
                    monkeypatch.setattr(app.state.copilot_api.copilot, "execute", failed)
                    body = {"request_key": key, "revision": 1, "message": "Сделай два объявления."}
                    response = await owner.post(path, json=body)
                    assert response.json()["state"] == "failed", response.text
                    assert response.json()["assistant_message"] is None
                    app.state.copilot_api = composition()
                    assert (await second_device.get(f"/v2/threads/{thread}/requests/{key}")).json()["state"] == "failed"
                    assert (await owner.post(path, json=body)).json()["state"] == "failed"
                    interpreter.assert_awaited_once()
                    failed.assert_awaited_once()
                    async with mvp_database() as db:
                        receipt = (await db.scalars(select(MarketingRun).where(
                            MarketingRun.workflow_type == WORKSPACE_RECEIPT,
                            MarketingRun.state_json["outcome"].astext == "rejected",
                        ))).one()
                        diagnostic = receipt.state_json["diagnostic"]
                        assert diagnostic["module"] == "MARKET_ANALYSIS"
                        assert diagnostic["failed_rule"] == "observation_support_required"
                        assert diagnostic["correlation_id"] == receipt.run_id
                        assert "observation_support_required" not in response.text
                    return
                if kind in {"rejected", "provider_invalid"}:
                    rejected = AsyncMock(return_value=(json.dumps({"words": ["Недопустимый", "текст"]}), {}))
                    if kind == "provider_invalid":
                        rejected.side_effect = ExecutionInvalid()
                    monkeypatch.setattr(assistant_core, "openai_chat", rejected)
                    body = {"request_key": key, "revision": 1,
                            "message": "In English, name a useful metric, at most six words."}
                    response = await owner.post(path, json=body)
                    if kind == "provider_invalid":
                        assert response.json()["state"] == "ambiguous"
                        assert (await second_device.get(f"/v2/threads/{thread}/requests/{key}")).json()["state"] == "ambiguous"
                        assert (await owner.post(path, json=body)).json()["state"] == "ambiguous"
                        rejected.assert_awaited_once()
                        return
                    assert response.status_code == 200 and response.json()["state"] == "failed", response.text
                    assert response.json()["assistant_message"] is None
                    assert response.json()["next_action"] == "start_new_request"
                    mid = response.json()["user_message"]["id"]
                    app.state.copilot_api = composition()
                    assert (await second_device.get(f"/v2/threads/{thread}/requests/{key}")).json()["state"] == "failed"
                    assert (await owner.get(f"/v2/messages/{mid}/result")).status_code == 410
                    assert (await owner.post(path, json=body)).json()["state"] == "failed"
                    rejected.assert_awaited_once()
                    interpreter.assert_awaited_once()
                    return
                if kind == "dialogue":
                    assert features["web_chat"]
                    attempts = []
                    entered, release = asyncio.Event(), asyncio.Event()

                    async def model(*, messages, **options):
                        prompt = messages[-1]["content"].removeprefix("INPUT_JSON:\n")
                        wire = json.loads(prompt)
                        if "last_user_message" not in wire:
                            return json.dumps(wire), {}
                        attempts.append(wire)
                        question = wire["last_user_message"]
                        if "отзыва" in question:
                            entered.set()
                            await release.wait()
                        if "таблиц" in question:
                            rows = options["response_format"]["schema"]["properties"]["rows"]
                            assert rows["minItems"] == rows["maxItems"] == 3
                            return json.dumps({"rows": [["Пункт", "План"], ["Канал", "Пилот"], ["Шаг", "Заявки"]]}), {}
                        if "предложений" in question:
                            text = "Выберите канал. Запустите пилот. Измерьте заявки."
                        else:
                            text = "Сначала выберите канал. Второй пункт: запустите пилот QA-ANCHOR."
                        return json.dumps({"reply": text, "follow_up_question": None, "actions": []}), {}

                    monkeypatch.setattr(assistant_core, "openai_chat", model)
                    monkeypatch.setattr(qc_shortener, "openai_chat", model)

                    async def send(browser, message, *, endpoint=path, **extra):
                        identifier = str(uuid4())
                        request_key = "w-" + identifier[:14] + "7" + identifier[15:]
                        body = {"request_key": request_key, "revision": 1, "message": message, **extra}
                        response = await browser.post(endpoint, json=body)
                        if authenticated and response.status_code == 202:
                            from app.services.workspace_queue import WorkspaceWorker
                            assert response.json()["state"] == "queued"
                            assert await WorkspaceWorker(mvp_database, app.state.copilot_api).once()
                            status = await browser.get("/v2/messages/" + response.json()["user_message"]["id"])
                            if status.json().get("state") != "running":
                                response = status
                        return response, body

                    first, _ = await send(owner, "Как продвигать QA-FIRST с контактом fake@example.com?")
                    assert first.status_code == 200 and first.json()["state"] == "completed", first.text
                    assert first.json()["assistant_message"]["result"]["result_kind"] == "CHAT_REPLY"
                    assert attempts[-1]["last_messages"] == []
                    assert "fake@example.com" not in json.dumps(attempts)
                    assert "fake@example.com" not in interpreter.await_args.kwargs["text"]
                    app.state.copilot_api = composition()
                    second, body = await send(second_device, "Подробнее распиши второй пункт")
                    assert second.status_code == 200 and second.json()["state"] == "completed", second.text
                    history = attempts[-1]["last_messages"]
                    assert [turn["role"] for turn in history] == ["user", "assistant"]
                    assert "QA-FIRST" in history[0]["text"] and "QA-ANCHOR" in history[1]["text"]
                    assert all(set(turn) == {"role", "text"} for turn in history)
                    assert thread not in json.dumps(attempts) and key not in json.dumps(attempts)
                    if authenticated:
                        async with mvp_database() as db:
                            row = await db.get(WorkspaceMessage, UUID(second.json()["user_message"]["id"]))
                            assert "dialogue" not in row.generation_context
                            assert "QA-FIRST" not in json.dumps(row.generation_context)
                            assert (await workspace_requests.resume_context(db, row)).dialogue[0]["user"] == history[0]["text"]
                    before = len(attempts)
                    assert (await second_device.post(path, json=body)).json() == second.json()
                    reply = second.json()["assistant_message"]["id"]
                    assert (await owner.get(f"/v2/messages/{reply}/result")).status_code == 200
                    assert len(attempts) == before
                    brief, _ = await send(owner, "Сократи предыдущий ответ до трёх предложений")
                    assert brief.json()["assistant_message"]["result"]["presentation"]["payload"]["reply"].count(".") == 3
                    if authenticated:
                        # Even after later replies, retry/revision uses the original cutoff.
                        async with mvp_database() as db:
                            row = await db.get(WorkspaceMessage, UUID(second.json()["user_message"]["id"]))
                            original_context = await workspace_requests.resume_context(db, row)
                            assert len(original_context.dialogue) == 1
                            assert original_context.dialogue[0]["user"] == history[0]["text"]
                    table, _ = await send(owner, "Представь предыдущий ответ в виде таблицы из трёх строк")
                    table_text = table.json()["assistant_message"]["result"]["presentation"]["payload"]["reply"]
                    assert table_text.splitlines()[1] == "| --- | --- |" and "| Канал |" in table_text
                    for _ in range(5):
                        response, _ = await send(owner, "Продолжай " + "Б" * 800)
                        assert response.json()["state"] == "completed"
                    assert all(len(item["last_messages"]) <= 8 and
                               len(json.dumps(item["last_messages"], ensure_ascii=False).encode()) <= MAX_CONTEXT_BYTES
                               for item in attempts)

                    interpreter.side_effect = intent_model(IntentKind.MARKETING_STRATEGY)
                    with monkeypatch.context() as patch:
                        if authenticated:
                            # The graph commits before the Workspace receipt. Lose that
                            # final write, then recover the existing graph without intent replay.
                            from app.marketing_copilot.api_errors import ProviderUnavailable
                            patch.setattr(app.state.copilot_api.executions, "finish",
                                          AsyncMock(side_effect=ProviderUnavailable()))
                        strategy, strategy_body = await send(owner, "Build a marketing strategy", context=CONTEXT)
                    assert strategy.status_code == 202, strategy.text
                    async with mvp_database() as db:
                        run_id = await db.scalar(select(MarketingRun.run_id).where(
                            MarketingRun.user_id == uid, MarketingRun.input_json.has_key("workspace_scope"),
                            MarketingRun.workflow_type != WORKSPACE_RECEIPT))
                    await drain(app.state.copilot_api.copilot.graph_service, mvp_database, run_id)
                    accepted = await owner.get(f"/v2/threads/{thread}/requests/{strategy_body['request_key']}")
                    assert accepted.json()["assistant_message"]["result"]["result_kind"] == "RUN"
                    calls = len(modules.calls) if hasattr(modules, "calls") else None
                    interpreter.side_effect = intent_model(IntentKind.CONVERSATION)
                    revision, _ = await send(owner, "Скорректируй стратегию с бюджетом 70 000 рублей")
                    assert revision.json()["assistant_message"]["result"]["result_kind"] == "CHAT_REPLY", revision.text
                    assert "70 000" in attempts[-1]["last_user_message"]
                    assert "strategic_diagnosis" in attempts[-1]["last_messages"][-1]["text"]
                    if calls is not None:
                        assert len(modules.calls) == calls
                    interpreter.side_effect = intent_model(IntentKind.CONVERSATION)

                    for follow_up in (
                        "А второй вариант чем лучше?",
                        "Мне нравится начало, но концовку переделай",
                        "Сделай примерно то же самое, только для другой аудитории",
                        "Оставь первый и последний пункты",
                        "Какая часть этого плана самая дорогая?",
                        "Что изменится, если сократить бюджет вдвое?",
                        "Можешь объяснить проще?",
                        "Вернись к первоначальной идее",
                    ):
                        continued, _ = await send(owner, follow_up)
                        assert continued.json()["assistant_message"]["result"]["result_kind"] == "CHAT_REPLY"
                        assert attempts[-1]["last_messages"]
                        assert "authorized earlier reply" in interpreter.await_args.kwargs["instruction"]

                    interpreter.side_effect = intent_model(IntentKind.MARKETING_STRATEGY)
                    rebuild, rebuild_body = await send(
                        owner, "Полностью переделай стратегию под другую аудиторию", context=CONTEXT,
                    )
                    assert rebuild.status_code == 202, rebuild.text
                    async with mvp_database() as db:
                        rebuild_id = await db.scalar(select(MarketingRun.run_id).where(
                            MarketingRun.user_id == uid,
                            MarketingRun.input_json["workspace_scope"]["request_key"].astext == rebuild_body["request_key"],
                            MarketingRun.workflow_type != WORKSPACE_RECEIPT,
                        ))
                    assert rebuild_id is not None
                    await drain(app.state.copilot_api.copilot.graph_service, mvp_database, rebuild_id)
                    recovered = await owner.get(f"/v2/threads/{thread}/requests/{rebuild_body['request_key']}")
                    assert recovered.json()["assistant_message"]["result"]["result_kind"] == "RUN", recovered.text
                    interpreter.side_effect = intent_model(IntentKind.CONVERSATION)

                    other = await owner.post(f"/v2/projects/{project}/threads", json={"kind": "copilot"})
                    response, _ = await send(owner, "Как проверить рекламный канал?",
                                             endpoint=f"/v2/threads/{other.json()['id']}/messages")
                    assert response.json()["state"] == "completed" and not attempts[-1]["last_messages"]
                    response, _ = await send(viewer, "Как проверить рекламный канал?")
                    assert response.json()["state"] == "completed" and not attempts[-1]["last_messages"]
                    other_project = uuid4()
                    async with mvp_database.begin() as db:
                        db.add(Project(id=other_project, org_id=org, name="Other synthetic project", created_by=uid))
                        await db.flush()
                        db.add(ProjectBrand(project_id=other_project, org_id=org, brand_name="Coffee",
                                            product_description="Filter coffee", goals=[]))
                    project_thread = await owner.post(f"/v2/projects/{other_project}/threads", json={"kind": "copilot"})
                    response, _ = await send(owner, "Что тестировать в другом проекте?",
                                             endpoint=f"/v2/threads/{project_thread.json()['id']}/messages")
                    assert response.json()["state"] == "completed" and not attempts[-1]["last_messages"]
                    async with mvp_database.begin() as db:
                        brand = await db.get(ProjectBrand, project)
                        brand.version += 1
                    response, _ = await send(owner, "Как проверить рекламный канал после обновления?")
                    assert response.json()["state"] == "completed" and not attempts[-1]["last_messages"]
                    async with mvp_database.begin() as db:
                        await db.execute(update(Membership).where(Membership.org_id == org, Membership.user_id == uid)
                                         .values(role="owner"))
                    response, _ = await send(owner, "Как проверить рекламный канал при новом доступе?")
                    assert response.json()["state"] == "completed" and not attempts[-1]["last_messages"]
                    before = len(attempts)
                    pending = asyncio.create_task(send(owner, "Проверка отзыва доступа"))
                    try:
                        await asyncio.wait_for(entered.wait(), timeout=5)
                        async with mvp_database.begin() as db:
                            await db.execute(update(Membership).where(Membership.org_id == org, Membership.user_id == uid)
                                             .values(revoked_at=func.now()))
                    finally:
                        release.set()
                        revoked, revoked_body = await pending
                    assert revoked.status_code == 404
                    assert (await owner.post(path, json=revoked_body)).status_code == 404
                    assert len(attempts) == before + 1
                    async with mvp_database() as db:
                        assert await db.scalar(select(WorkspaceResultSnapshot.id).join(WorkspaceMessage,
                            WorkspaceMessage.id == WorkspaceResultSnapshot.request_id).where(
                            WorkspaceMessage.author_id == uid, WorkspaceMessage.request_key == revoked_body["request_key"])) is None
                    return
                if kind.startswith("queue_"):
                    from app.llm import spend_journal as journal
                    from app.llm.provider_admission import ProviderBudgetExhausted
                    from tests.test_spend_journal import OK, WIRE

                    payload = {"request_key": key, "revision": 1, "message": "Рассчитай лиды при бюджете 10000 и CPL 500"}
                    if kind == "queue_paused":
                        monkeypatch.setattr(settings, "PROVIDER_DISPATCH_ENABLED", False)
                        response = await owner.post(path, json=payload)
                        assert response.json()["state"] == "failed"
                        assert response.json()["user_message"]["state_reason"] == "provider_paused"
                        assert response.json()["next_action"] == "none"
                        interpreter.assert_not_awaited()
                        return
                    if kind == "queue_budget":
                        interpreter.side_effect = ProviderBudgetExhausted("UNSAFE_PROVIDER_DETAILS")
                        response = await owner.post(path, json=payload)
                        assert response.json()["state"] == "failed"
                        assert response.json()["user_message"]["state_reason"] == "provider_budget_exhausted"
                        assert response.json()["next_action"] == "none"
                        assert "UNSAFE_PROVIDER_DETAILS" not in response.text
                        async with mvp_database() as db:
                            receipt = await db.scalar(select(MarketingRun).where(
                                MarketingRun.user_id == uid, MarketingRun.workflow_type == WORKSPACE_RECEIPT))
                            assert receipt.state_json == {} and receipt.error == "provider_budget_exhausted"
                        assert (await owner.post(path, json=payload)).json() == response.json()
                        interpreter.assert_awaited_once()
                        return
                    with journal.runtime_operation("telegram", [viewer_uid, "key"], ["other"]):
                        ticket = await journal.standard(uuid4().hex, "text", WIRE, "main")
                    response = await owner.post(path, json=payload)
                    assert response.status_code == 202 and response.headers["retry-after"] == "2"
                    assert response.json()["state"] == "pending"
                    assert response.json()["user_message"]["state_reason"] == "provider_busy"
                    assert response.json()["next_action"] == "resubmit_same_key"
                    assert (await owner.post(path, json=payload)).status_code == 202
                    assert (await owner.post(path, json=dict(payload, message="Changed"))).status_code == 409
                    interpreter.assert_not_awaited()
                    mid = response.json()["user_message"]["id"]
                    cancel = f"/v2/messages/{mid}/cancel"
                    assert (await viewer.post(cancel)).status_code == 404
                    assert (await stranger.post(cancel)).status_code == 404
                    app.state.copilot_api = composition()
                    if kind == "queue_resume":
                        from app.services import web_usage
                        with monkeypatch.context() as patch:
                            denied = AsyncMock(side_effect=web_usage.UsageDenied(403, "feature_disabled"))
                            patch.setattr(web_usage, "require_paid_dispatch", denied)
                            assert (await second_device.post(path, json=payload)).status_code == 403
                            assert (await owner.get(f"/v2/messages/{mid}")).json()["state"] == "pending"
                            interpreter.assert_not_awaited()
                    if kind == "queue_cancel":
                        stopped = await second_device.post(cancel)
                        assert stopped.status_code == 200 and stopped.json()["state"] == "expired"
                        assert stopped.json()["user_message"]["state_reason"] == "never_admitted"
                    await ticket.finish(httpx.Response(200, json=OK), True)
                    recovered = await owner.get(f"/v2/threads/{thread}/requests/{key}")
                    if kind == "queue_cancel":
                        assert recovered.json()["state"] == "expired"
                        assert (await owner.post(path, json=payload)).json()["state"] == "expired"
                        interpreter.assert_not_awaited()
                    else:
                        assert recovered.json()["user_message"]["state_reason"] is None
                        assert recovered.json()["next_action"] == "resubmit_same_key"
                        await asyncio.gather(owner.post(path, json=payload), second_device.post(path, json=payload))
                        assert (await owner.get(f"/v2/messages/{mid}")).json()["state"] == "completed"
                        assert (await owner.post(cancel)).status_code == 409
                        interpreter.assert_awaited_once()
                    assert len(journal.inspect(authority)) == 1
                    return
                if kind == "remove_pending":
                    parked, resume = asyncio.Event(), asyncio.Event()
                    execute = workspace_requests.execute_prepared

                    async def park_before_claim(*args):
                        parked.set()
                        await resume.wait()
                        return await execute(*args)

                    monkeypatch.setattr(workspace_requests, "execute_prepared", park_before_claim)
                    payload = {"request_key": key, "revision": 1, "message": "Рассчитай лиды при бюджете 10000 и CPL 500"}
                    submission = asyncio.create_task(owner.post(path, json=payload))
                    try:
                        await asyncio.wait_for(parked.wait(), timeout=5)
                        recovery = await second_device.get(f"/v2/threads/{thread}/requests/{key}")
                        assert recovery.json()["next_action"] == "resubmit_same_key"
                        assert (await second_device.delete(f"/v2/threads/{thread}")).status_code == 204
                    finally:
                        resume.set()
                        response = await submission
                    assert response.status_code == 404
                    assert (await owner.post(path, json=payload)).status_code == 404
                    interpreter.assert_not_awaited()
                    return
                if kind == "continuation":
                    root = {"request_key": key, "revision": 1, "message": "Write a marketing post",
                            "context": {"product": ""}}
                    clarify = await owner.post(path, json=root)
                    assert clarify.status_code == 200 and clarify.json()["state"] == "needs_input", clarify.text
                    assert (await owner.get(f"/v2/threads/{thread}/requests/{key}")).json()["state"] == "needs_input"
                    assert not modules.calls
                    answered = {**root, "revision": 2, "context": {"message": "Introduce appointment reminders",
                                                                 "product": "Scheduling software"}}
                    accepted = await owner.post(path, json=answered)
                    assert accepted.status_code == 200 and accepted.json()["state"] == "completed", accepted.text
                    assert (await owner.post(path, json=answered)).json() == accepted.json()
                    assert len(modules.calls) == 1
                    continued = {"request_key": key[:-1] + "6", "revision": 1, "message": "Write a second marketing post"}
                    second = await owner.post(path, json=continued)
                    assert second.status_code == 200 and second.json()["state"] == "completed", second.text
                    assert len(modules.calls) == 2 and "Introduce appointment reminders" in modules.calls[-1]["text"]
                    async with mvp_database.begin() as db:
                        brand = await db.get(ProjectBrand, project)
                        brand.version += 1
                    third = await owner.post(path, json={**continued, "request_key": key[:-1] + "7"})
                    assert third.status_code == 200 and third.json()["state"] == "needs_input", third.text
                    assert len(modules.calls) == 2
                    return
                payload = {"request_key": key, "revision": 1,
                           "message": "Build a strategy" if graph_case else "Рассчитай лиды при бюджете 10000 и CPL 500"}
                if graph_case:
                    payload["context"] = CONTEXT
                if live:
                    async with mvp_database() as db:
                        brand = await db.get(ProjectBrand, project)
                        membership = await db.get(Membership, (org, uid))
                        approval_scope = WorkspaceScope(
                            owner_id=uid, org_id=org, project_id=project, thread_id=UUID(thread),
                            message_id=uuid4(), request_key=key, revision=1,
                            membership_version=membership.version, brand_version=brand.version,
                        )
                        fixture = {"message": payload["message"], "context": CONTEXT}
                        admission = {
                            synthetic_input_digest(approval_scope, "submission", fixture, brand=brand_fields(brand)),
                            synthetic_input_digest(approval_scope, "submission", {
                                "message": "Объясни предыдущий ответ",
                            }, brand=brand_fields(brand)),
                            *(synthetic_input_digest(approval_scope, "mentor_question", question)
                              for question in ("Как выбрать критерий?", "Иная задача")),
                        }
                    assert (await owner.post(path, json=payload)).status_code == 403
                    interpreter.assert_not_awaited()
                    monkeypatch.setattr(settings, "WEB_WORKSPACE_STAGING_INPUT_SHA256", admission)
                    assert (await owner.post(path, json={**payload, "message": "Unreviewed user input"})).status_code == 403
                    other = await owner.post(f"/v2/projects/{project}/threads", json={"kind": "copilot"})
                    other_path = f"/v2/threads/{other.json()['id']}/messages"
                    assert (await owner.post(other_path, json=payload)).status_code == 403
                    interpreter.assert_not_awaited()
                assert (await viewer.post(path, json=payload)).status_code == 403
                assert (await owner.post(path, json={**payload, "channel": "telegram"})).status_code == 422
                first, duplicate = await asyncio.gather(owner.post(path, json=payload), second_device.post(path, json=payload))
                assert first.status_code in {200, 202}, first.text
                assert duplicate.status_code in {200, 202}, duplicate.text
                assert interpreter.await_count == 1
                assert "UNSAFE_PROVIDER_DETAILS" not in first.text
                assert (await owner.post(path, json={**payload, "message": "Changed"})).json()["code"] == "request_conflict"
                message_id = first.json()["user_message"]["id"]
                if live:
                    async with mvp_database() as db:
                        message = await db.get(WorkspaceMessage, UUID(message_id))
                        assert has_synthetic_record(message)
                        message.generation_context = {**message.generation_context, "dialogue": [{"user": "Injected"}]}
                        assert not has_synthetic_record(message)
                assert duplicate.json()["user_message"]["id"] == message_id
                key_path = f"/v2/threads/{thread}/requests/{key}"
                result_path = f"/v2/messages/{message_id}/result"
                assert (await viewer.get(key_path)).status_code == 404
                assert (await stranger.get(key_path)).status_code == 404
                assert (await stranger.get(result_path)).status_code == 404

                # Recover in a new composition without resubmitting to the interpreter.
                restarted = composition()
                app.state.copilot_api = restarted
                if graph_case:
                    assert first.json()["state"] == "running"
                    assert first.json()["next_action"] == "poll"
                    assert (await owner.get(f"/v2/threads/{thread}")).json()["in_flight"]["message_id"] == message_id
                    assert (await owner.get(result_path)).json()["code"] == "result_not_ready"
                    assert (await owner.post(path, json={**payload, "request_key": key[:-1] + "3"})).json()["code"] == "thread_busy"
                    assert await redis.wait() is not None
                    await redis.client.delete(redis.key)
                    async with mvp_database() as db:
                        run_id = await db.scalar(select(MarketingRun.run_id).where(
                            MarketingRun.user_id == uid, MarketingRun.input_json.has_key("workspace_scope"),
                            MarketingRun.workflow_type != WORKSPACE_RECEIPT))
                    if kind == "graph_reserved":
                        from tests.test_responses_governance_postgresql import fault

                        async with fault(mvp_database, run_id, "receipt"):
                            await drain(restarted.copilot.graph_service, mvp_database, run_id)
                    else:
                        await drain(restarted.copilot.graph_service, mvp_database, run_id)
                    if wire_failure:
                        uncertain = kind != "graph_bad_output"
                        async with mvp_database() as db:
                            run = await db.get(MarketingRun, run_id)
                            assert run.status == "failed"
                            call, = run.input_json["responses_retry"]["calls"]
                            assert call["outcome"] == {
                                "graph_disconnect": "unknown", "graph_reserved": "reserved",
                                "graph_timeout": "unknown", "graph_bad_output": "success",
                            }[kind]
                        before = await accounting()
                        app.state.copilot_api = composition()
                        for response in await asyncio.gather(second_device.get(key_path), owner.get(key_path),
                                                             owner.post(path, json=payload)):
                            result = response.json()
                            assert result["state"] == ("ambiguous" if uncertain else "failed")
                            assert result["next_action"] == "none"
                            assert result["user_message"]["state_reason"] == ("provider_spend_unknown" if uncertain else None)
                            assert (result["assistant_message"] is None) == uncertain
                            assert "PRIVATE" not in response.text
                        assert (await owner.get(result_path)).status_code == (410 if uncertain else 200)
                        assert (await second_device.get(result_path)).status_code == (410 if uncertain else 200)
                        assert before == await accounting()
                        assert len(sends) == interpreter.await_count == 1
                        return
                    assert modules.calls
                    if not live:
                        with recovery_mode(monkeypatch, tmp_path, mvp_database):
                            missing = await owner.get(result_path)
                            assert missing.status_code == 409 and missing.json()["code"] == "result_not_ready"

                recovered = await owner.get(key_path)
                assert recovered.status_code == 200, recovered.text
                if kind == "ambiguous":
                    assert recovered.json()["state"] == "ambiguous"
                    assert recovered.json()["next_action"] == "none"
                    assert recovered.json()["user_message"]["state_reason"] == "provider_spend_unknown"
                    assert (await owner.get(result_path)).status_code == 410
                    assert (await owner.post(path, json=payload)).json()["state"] == "ambiguous"
                    async with mvp_database.begin() as db:
                        await db.execute(delete(MarketingRun).where(
                            MarketingRun.user_id == uid, MarketingRun.workflow_type == WORKSPACE_RECEIPT))
                    expired = (await owner.post(path, json=payload)).json()
                    assert expired["state"] == "expired" and expired["next_action"] == "none"
                else:
                    assert recovered.json()["state"] == "completed", recovered.text
                    snap = recovered.json()["assistant_message"]["result"]
                    assert snap is not None, recovered.json()["assistant_message"]["result_status"]
                    assert snap["result_kind"] == ("RUN" if graph_case else "DIRECT_RESULT")
                    if kind in {"direct", "local_after_pause"}:
                        assert snap["presentation"]["payload"]["calculation"]["outputs"]["leads"] == "20"
                    assert (await owner.get(result_path)).json() == snap
                    assert (await owner.get("/v2/messages/" + snap["message_id"])).json() == recovered.json()
                    assert (await viewer.get(result_path)).json()["author"]["is_self"] is False
                    assert (await owner.get(path)).json()["items"][1]["result"] == snap
                    async with mvp_database.begin() as db:
                        await db.execute(delete(MarketingRun).where(
                            MarketingRun.user_id == uid, MarketingRun.workflow_type == WORKSPACE_RECEIPT))
                    assert (await owner.get(result_path)).json() == snap
                    assert (await owner.post(path, json=payload)).json() == recovered.json()
                    if graph_case:
                        mentor = "/v2/messages/" + snap["message_id"] + "/mentor"
                        missing = await owner.get(mentor)
                        assert missing.status_code == 404 and missing.json()["code"] == "mentor_explanation_missing"
                        assert (await stranger.get(mentor)).status_code == 404
                        assert (await viewer.post(mentor)).status_code == 403
                        explanation = await owner.post(mentor)
                        assert explanation.status_code == 200 and explanation.json()["can_ask"], explanation.text
                        assert len(explanation.json()["explanation"]["sections"]) == 8
                        assert (await owner.get(mentor)).json() == explanation.json()
                        assert (await viewer.get(mentor)).json()["code"] == "forbidden"
                        question = {"request_key": "w-01939f6c-8a10-7c3e-9b1a-4d5e6f708194", "question": "Как проверить гипотезу?"}
                        assert (await viewer.post(mentor + "/questions", json=question)).status_code == 403
                        if live:
                            unreviewed = {**question, "question": "Unreviewed mentor question"}
                            assert (await owner.post(mentor + "/questions", json=unreviewed)).status_code == 403
                            mentor_model.assert_not_awaited()
                            saved_admission = admission - {synthetic_input_digest(
                                approval_scope, "mentor_question", "Как выбрать критерий?")}
                            monkeypatch.setattr(settings, "WEB_WORKSPACE_STAGING_PRIOR_MENTOR_CORPORA",
                                                (frozenset(admission),))
                            monkeypatch.setattr(settings, "WEB_WORKSPACE_STAGING_INPUT_SHA256", saved_admission)
                            revoked = {"question": "Иная задача", "request_key": question["request_key"][:-1] + "6"}
                            assert (await owner.post(mentor + "/questions", json=revoked)).status_code == 403
                            mentor_model.assert_not_awaited()
                            added = synthetic_input_digest(approval_scope, "mentor_question", question["question"])
                            monkeypatch.setattr(settings, "WEB_WORKSPACE_STAGING_INPUT_SHA256", admission | {added})
                            async with mvp_database() as db:
                                source = await db.get(WorkspaceMessage, UUID(message_id))
                                assert has_synthetic_record(source, mentor=True)
                                assert not has_synthetic_record(source)
                        if revoke_after_call:
                            await check_revoked_receipt(owner, second_device, uid, mentor, question)
                            return
                        answer = await owner.post(mentor + "/questions", json=question)
                        assert answer.status_code == 200, answer.text
                        assert (await owner.post(mentor + "/questions", json=question)).json() == answer.json()
                        assert (await owner.post(mentor + "/questions", json={**question, "question": "Иная задача"})).status_code == 409
                        assert mentor_model.await_count == 1
                        history = await owner.get(mentor + "/questions")
                        assert history.json()["history"]["turns"][0]["answer"] == answer.json()["answer"]
                        assert (await viewer.get(mentor + "/questions")).json()["code"] == "forbidden"
                        assert (await stranger.get(mentor + "/questions")).status_code == 404
                        mentor_model.side_effect = httpx.ReadTimeout("PRIVATE_MENTOR_PROVIDER_DETAIL")
                        another = {**question, "request_key": question["request_key"][:-1] + "5"}
                        assert (await owner.post(mentor + "/questions", json=another)).status_code == 503
                        assert (await owner.post(mentor + "/questions", json=another)).status_code == 503
                        assert mentor_model.await_count == 2
                        questions = mentor + "/questions"
                        accepted_path = questions + "/" + question["request_key"]
                        unknown_path = questions + "/" + another["request_key"]
                        terminal = {**question, "request_key": question["request_key"][:-1] + "7"}
                        terminal_path = questions + "/" + terminal["request_key"]
                        mentor_model.side_effect = None
                        mentor_model.return_value = json.dumps({
                            "focus": "verification", "paragraphs": ["Запланируйте тестовую партию из 781 участников."],
                            "source_sections": ["verification"], "unknowns": [],
                        })
                        refused = await owner.post(questions, json=terminal)
                        assert refused.status_code == 500 and refused.json()["code"] == "mentor_answer_rejected"
                        app.state.copilot_api = composition()
                        assert (await second_device.get(accepted_path)).json() == answer.json()
                        unknown = await second_device.get(unknown_path)
                        assert unknown.status_code == 503 and unknown.json()["code"] == "temporarily_unavailable"
                        for result in (refused, await second_device.get(terminal_path), await owner.post(questions, json=terminal)):
                            assert result.status_code == 500
                            assert result.json() == {"schema_version": "web_api.v2", "kind": "ERROR",
                                                     "code": "mentor_answer_rejected", "request_id": result.headers["X-Request-ID"]}
                            assert "retry-after" not in result.headers and "no-store" in result.headers["cache-control"]
                        assert (await viewer.get(terminal_path)).status_code == 403
                        assert (await stranger.get(terminal_path)).status_code == 404
                        assert (await owner.get(terminal_path[:-1] + "8")).status_code == 404
                        assert (await owner.get(questions + "/bad")).status_code == 422
                        assert (await owner.get(questions)).json() == history.json()
                        assert mentor_model.await_count == 3
                        if not live:
                            with recovery_mode(monkeypatch, tmp_path, mvp_database):
                                for endpoint in ("/v2/me", f"/v2/orgs/{org}/projects", f"/v2/projects/{project}",
                                            f"/v2/projects/{project}/threads", f"/v2/threads/{thread}"):
                                    assert (await owner.get(endpoint)).status_code == 200, endpoint
                                assert (await owner.get(result_path)).json() == snap
                                assert (await owner.get(key_path)).json() == recovered.json()
                                assert (await owner.get(path)).json()["items"][1]["result"] == snap
                                assert (await owner.get(mentor)).json() == {**explanation.json(), "can_ask": False}
                                assert (await owner.get(questions)).json() == {**history.json(), "can_ask": False}
                                assert (await owner.get(accepted_path)).json() == answer.json()
                                for endpoint, status, code in ((terminal_path, 500, "mentor_answer_rejected"),
                                                          (unknown_path, 503, "temporarily_unavailable")):
                                    result = await owner.get(endpoint)
                                    assert result.status_code == status and result.json()["code"] == code
                                for endpoint in (result_path, accepted_path, terminal_path, unknown_path):
                                    assert (await stranger.get(endpoint)).status_code == 404
                                assert (await viewer.get(accepted_path)).status_code == 403
                                assert (await owner.post(questions, json=question)).status_code == 503
                                assert mentor_model.await_count == 3
                            # Simulate a lost commit acknowledgement, then a loss before commit.
                            # Only the first outcome can be proven by a subsequent receipt read.
                            service = app.state.copilot_api.mentor
                            finish = service._finish_question
                            for suffix, committed in (("8", True), ("9", False)):
                                async def lost_ack(*args, **kwargs):
                                    if committed:
                                        await finish(*args, **kwargs)
                                    raise TimeoutError("private commit failure")

                                uncertain = {**question, "request_key": terminal["request_key"][:-1] + suffix}
                                with monkeypatch.context() as patch:
                                    patch.setattr(service, "_finish_question", lost_ack)
                                    failure = await owner.post(questions, json=uncertain)
                                    assert failure.status_code == 503 and failure.json()["code"] == "temporarily_unavailable"
                                receipt = await second_device.get(questions + "/" + uncertain["request_key"])
                                assert receipt.status_code == (500 if committed else 503)
                                assert receipt.json()["code"] == ("mentor_answer_rejected" if committed else "temporarily_unavailable")
                            assert mentor_model.await_count == 5
                        if live:
                            monkeypatch.setattr(settings, "WEB_WORKSPACE_STAGING_INPUT_SHA256", admission)
                assert interpreter.await_count == 1
                if live:
                    interpreter.side_effect = intent_model(IntentKind.CONVERSATION)
                    dialogue_calls = []

                    async def dialogue_model(*, messages, **options):
                        prompt = json.loads(messages[-1]["content"].removeprefix("INPUT_JSON:\n"))
                        if "last_user_message" not in prompt:
                            return json.dumps(prompt), {}
                        dialogue_calls.append(prompt)
                        return json.dumps({"reply": "Проверьте качество заявок.", "follow_up_question": None, "actions": []}), {}

                    monkeypatch.setattr(assistant_core, "openai_chat", dialogue_model)
                    monkeypatch.setattr(qc_shortener, "openai_chat", dialogue_model)
                    followup = {"request_key": key[:-1] + "9", "revision": 1, "message": "Объясни предыдущий ответ"}
                    continuation = await owner.post(path, json=followup)
                    assert continuation.status_code == 200 and continuation.json()["state"] == "completed", continuation.text
                    history = dialogue_calls[-1]["last_messages"]
                    assert [turn["role"] for turn in history] == ["user", "assistant"]
                    assert history[0]["text"] == "Build a strategy" and history[1]["text"]
                    accepted = continuation.json()["assistant_message"]["id"]
                    assert (await owner.get(f"/v2/messages/{accepted}/result")).status_code == 200
                    assert len(dialogue_calls) == 1
                if graph_case:
                    async with mvp_database.begin() as db:
                        await db.execute(update(Membership).where(
                            Membership.org_id == org, Membership.user_id == uid,
                        ).values(role="viewer"))
                    read_only = await owner.post(mentor)
                    assert read_only.status_code == 403 and read_only.json()["code"] == "forbidden"
                    saved = await owner.get(mentor)
                    assert saved.status_code == 200 and saved.json()["can_ask"] is False
        finally:
            if wire_failure:
                await set_envelope(mvp_database, 0)
            await redis.client.delete(redis.key)
            await redis.close()
            async with mvp_database.begin() as db:
                await db.execute(delete(Organization).where(Organization.id == org))
                if "uid" in locals():
                    await db.execute(delete(MarketingRun).where(MarketingRun.user_id.in_([uid, viewer_uid, foreign_uid])))
                    await db.execute(delete(User).where(User.id.in_([uid, viewer_uid, foreign_uid])))

    asyncio.run(run())
