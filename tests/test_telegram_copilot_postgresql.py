"""Offline Telegram -> authenticated API -> PostgreSQL -> real graph worker."""
import asyncio
import json
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import select

from app.config import settings
from app.models import BrandProfile, MarketingRun, OrchestrationPlanRecord, User
from app.marketing_copilot.contracts import IntentKind
from app.orchestration_runtime.worker import ModuleGraphWorker
from app.product_context import SnapshotField
from bot import copilot_flow as flow
from bot.copilot_client import CopilotClient
from bot.handlers.copilot import check_status
from tests.postgresql_support import mvp_database
from tests.test_copilot_api import application
from tests.test_copilot_api_postgresql import CONTEXT, configured, remove_actor
from tests.test_graph_postgresql import state as graph_state
from tests.test_module_executors import analyzer
from tests.test_product_context import OWN, PRODUCT, AUDIENCE, JOB, PRICE, LEADER, extraction, observation
from tests.test_strategy_builder import StrategyModel
from tests.test_telegram_copilot import message, context, click, text_sent


def wire(monkeypatch, api, *, app=None):
    original = httpx.AsyncClient
    app = app or application(api)
    calls = []
    def factory(**kwargs):
        return original(transport=httpx.ASGITransport(app=app), **kwargs)
    monkeypatch.setattr(httpx, "AsyncClient", factory)
    monkeypatch.setattr(settings, "API_BASE_URL", "http://backend")
    monkeypatch.setattr(settings, "BOT_BACKEND_TOKEN", "api-test")
    client = CopilotClient()
    original_execute = client.execute
    async def execute(actor, payload):
        calls.append(payload)
        return await original_execute(actor, payload)
    client.execute = execute
    monkeypatch.setattr(flow, "client", client)
    return calls


async def brand(db, actor, values):
    async with db() as session, session.begin():
        user = User(telegram_id=actor)
        session.add(user)
        await session.flush()
        session.add(BrandProfile(user_id=user.id, extra_json=values))


def test_telegram_explicit_competitor_and_ignored_url_use_real_http_composition(mvp_database, monkeypatch):
    async def check():
        actor = int(uuid.uuid4().hex[:12], 16)
        urls = ("https://competitor.example", "https://ignored.example")
        site = analyzer()
        site.analyze.return_value.url_summaries[0].update(url=urls[0], final_url=urls[0])
        api = configured(mvp_database, IntentKind.COMPETITOR_ANALYSIS, analyzer=site, intent_urls=urls)
        app = application(api)
        original_client = httpx.AsyncClient
        requests = []
        async def capture(request):
            requests.append(json.loads(request.content))
        def http_client(**kwargs):
            return original_client(transport=httpx.ASGITransport(app=app), event_hooks={"request": [capture]}, **kwargs)
        monkeypatch.setattr(httpx, "AsyncClient", http_client)
        monkeypatch.setattr(settings, "API_BASE_URL", "http://backend")
        monkeypatch.setattr(settings, "BOT_BACKEND_TOKEN", "api-test")
        # Exercise the unmodified client method, authenticated router and service.
        monkeypatch.setattr(flow, "client", CopilotClient())
        try:
            fsm = context(actor)
            msg = message("Проанализируй " + " ".join(urls), actor=actor)
            await flow.receive(msg, fsm)
            await click(fsm, msg, "competitor", "competitor", actor)
            await click(fsm, msg, "skip", "skip", actor)
            assert len(requests) == 1
            assert requests[0]["message"] == msg.text
            assert requests[0]["competitor_urls"] == [urls[0]]
            assert requests[0]["market_source_urls"] == []
            assert "Анализ конкурента" in text_sent(msg)
            assert (await fsm.get_data())["copilot_pending"] is None
            site.analyze.assert_awaited_once_with(urls[0])
        finally:
            await remove_actor(mvp_database, actor)
    asyncio.run(check())


def test_telegram_onboarding_plain_text_reaches_fake_provider_and_saved_history(mvp_database, monkeypatch):
    from aiogram import Bot
    from aiogram.methods import SendMessage

    from app.db import get_session
    from app.marketing_copilot.production import build_production_copilot_api
    from app.routers import projects, workflows
    from bot import project_navigation as nav
    from bot.main import create_dispatcher
    from tests.test_copilot_api import queue
    from tests.test_copilot_application import intent_model
    from tests.test_module_executors import FakeModel
    from tests.test_telegram_navigation import close_dispatcher, update

    actor = int(uuid.uuid4().hex[:12], 16)
    text = "Напиши пост. Запишитесь на пробное занятие."
    model = FakeModel()
    api = build_production_copilot_api(
        sessions=mvp_database, queue=queue(), analyzer=analyzer(), module_model=model,
        intent_model=intent_model(IntentKind.POST_GENERATION, facts={"message": "Запишитесь на пробное занятие"}),
    )
    app = application(api)
    app.include_router(workflows.router)
    app.include_router(projects.router)

    async def session():
        async with mvp_database() as db:
            yield db

    app.dependency_overrides[get_session] = session
    monkeypatch.setattr(workflows.workflow, "sessions", mvp_database)
    monkeypatch.setattr(settings, "TELEGRAM_ONBOARDING_ENABLED", True)
    monkeypatch.setattr(settings, "TELEGRAM_ONBOARDING_MODE", "all-users")
    monkeypatch.setattr(settings, "TELEGRAM_ONBOARDING_COHORT", frozenset())
    wire(monkeypatch, api, app=app)
    sent = []
    clock = 0

    async def send(method):
        nonlocal clock
        assert isinstance(method, SendMessage)
        sent.append(method.text)
        clock += 1
        return update(clock, method.text, actor=actor).message

    monkeypatch.setattr(Bot, "__call__", AsyncMock(side_effect=send))

    async def feed(dp, bot, value, message_id=None):
        nonlocal clock
        if message_id is None:
            clock += 1
            message_id = clock
        await dp.feed_update(bot, update(message_id, value, actor=actor))
        return message_id

    async def check():
        dp, bot = create_dispatcher(), Bot("123456:offline-token")
        try:
            await feed(dp, bot, "/start")
            assert sent[-1] == nav.WELCOME
            await feed(dp, bot, "Саша")
            await feed(dp, bot, "Мастерская мозаики")
            assert sent[-1] == nav.ONBOARDING_QUESTIONS["audience"]
            assert not model.calls
        finally:
            await close_dispatcher(dp, bot)
        dp, bot = create_dispatcher(), Bot("123456:offline-token")
        try:
            await feed(dp, bot, "/start")
            assert sent[-1] == nav.ONBOARDING_QUESTIONS["audience"]
            await feed(dp, bot, "Взрослые новички")
            final_answer = await feed(dp, bot, "Больше заявок на занятие")
            assert sent[-1] == nav.ONBOARDING_COMPLETE
        finally:
            await close_dispatcher(dp, bot)
        dp, bot = create_dispatcher(), Bot("123456:offline-token")
        try:
            await feed(dp, bot, "Больше заявок на занятие", final_answer)
            assert not model.calls
            await feed(dp, bot, text)
            assert len(model.calls) == 1, sent
            inputs = model.calls[0]["text"]
            assert all(value in inputs for value in ("Мастерская мозаики", "Взрослые новички", "Больше заявок на занятие"))
            assert any("Use the supplied product" in message for message in sent)
            await feed(dp, bot, "/history")
            assert "Use the supplied product" in sent[-1] or "Напиши пост" in sent[-1], sent[-1]
        finally:
            await close_dispatcher(dp, bot)
            await remove_actor(mvp_database, actor)

    asyncio.run(check())


@pytest.mark.parametrize("kind,request_text,expected", [
    (IntentKind.LEAD_FUNNEL_CALCULATION, "Рассчитай лиды при бюджете 10000 и CPL 500", "Лиды: 20"),
    (IntentKind.POST_GENERATION, "Напиши пост", "Use the supplied product"),
    (IntentKind.CONVERSATION, "Привет", "legacy"),
])
def test_telegram_sync_real_api_saves_receipt_without_graph_run(mvp_database, monkeypatch, kind, request_text, expected):
    from bot.handlers import chat
    legacy = AsyncMock()
    monkeypatch.setattr(chat, "_send_to_backend", legacy)
    async def check():
        actor = int(uuid.uuid4().hex[:12], 16)
        api = configured(mvp_database, kind)
        wire(monkeypatch, api)
        await brand(mvp_database, actor, CONTEXT)
        try:
            msg, fsm = message(request_text, actor=actor), context(actor)
            await flow.receive(msg, fsm)
            if expected == "legacy":
                legacy.assert_awaited_once_with(msg, request_text, actor_id=actor,
                    request_key=f"tg:{actor}:{actor}:{msg.message_id}")
                assert not msg.answer.called
            else:
                assert expected in text_sent(msg)
            async with mvp_database() as session:
                owner = await session.scalar(select(User.id).where(User.telegram_id == actor))
                rows = (await session.scalars(select(MarketingRun).where(MarketingRun.user_id == owner))).all()
                assert len(rows) == 1
                assert rows[0].workflow_type == "copilot_execution.v1"
                assert rows[0].status == "completed"
                assert rows[0].state_json["response"]["kind"] == {
                    IntentKind.LEAD_FUNNEL_CALCULATION: "DIRECT_RESULT",
                    IntentKind.POST_GENERATION: "MODULE_RESULT",
                    IntentKind.CONVERSATION: "CONVERSATION",
                }[kind]
        finally:
            await remove_actor(mvp_database, actor)
    asyncio.run(check())


@pytest.mark.parametrize("format_case", ["with_heading", "without_heading", "production_retest", "choose_prior_option"])
def test_followup_changes_telegram_reply_format_using_saved_chat_context(
    mvp_database, monkeypatch, format_case,
):
    import importlib

    from sqlalchemy import delete

    from app.db import get_session
    from app.marketing_copilot.production import build_production_copilot_api
    from app.models import Conversation, Message
    from app.routers import projects
    from app.services.chat_execution_service import ChatExecutionService
    from app.services.project_context_service import ProjectContextService
    from app.services.project_history_service import ProjectHistoryService
    from tests.test_copilot_api import queue
    from tests.test_copilot_application import intent_model

    first = "Обсудим продвижение библиотеки: сравни два способа отправить уведомления. Только таблица."
    revision = ("Теперь смени формат: по той же задаче дай один совет одним предложением "
                "и не длиннее 12 слов. Без таблицы, списка, заголовка и пояснений.")
    if format_case == "without_heading":
        revision = revision.replace(", заголовка", "")
    table = "Канал | Когда\nПочта | За сутки"
    if format_case == "production_retest":
        first = ("Для вымышленной службы доставки книг сравни Telegram и электронную почту. "
                 "Ответь только таблицей из 3 столбцов и 2 строк данных.")
        revision = "Теперь смени формат по той же задаче: один совет одним предложением до 12 слов."
        table = "Канал | Плюс | Минус\nTelegram | Скорость | Подписка\nПочта | Охват | Задержка"
    if format_case == "choose_prior_option":
        first = "Назови три канала поиска клиентов консультанта ровно тремя пунктами."
        revision = "А теперь назови самый подходящий из этих вариантов. Ответь одним предложением, без списка."
        table = "- Рекомендации клиентов.\n- Профессиональные сообщества.\n- Партнёрства с консультантами."
    advice = "Отправляйте читателям одно письмо за сутки до события."
    if format_case == "choose_prior_option":
        advice = "Начните с рекомендаций своих клиентов."
    initial_intent = intent_model(IntentKind.CONVERSATION)
    unclear_intent = intent_model(IntentKind.CONVERSATION, ambiguous=True)
    classifier = AsyncMock(side_effect=[initial_intent.return_value] + [unclear_intent.return_value] * 3)
    api = build_production_copilot_api(sessions=mvp_database, queue=queue(), intent_model=classifier)
    app = application(api)
    chat_router = importlib.import_module("app.routers.chat_router")
    app.include_router(projects.router)
    app.include_router(chat_router.router)

    async def session():
        async with mvp_database() as db:
            yield db

    app.dependency_overrides[get_session] = session
    monkeypatch.setattr(chat_router, "ChatExecutionService", lambda: ChatExecutionService(mvp_database))
    monkeypatch.setattr(settings, "TELEGRAM_ONBOARDING_ENABLED", False)
    monkeypatch.setattr("bot.handlers.chat._chat_action_indicator", AsyncMock())
    async def classify_scope(*, messages, **kwargs):
        context = json.loads(messages[1]["content"])
        first_choice_request = format_case == "choose_prior_option" and context.get("user_text") == first
        return json.dumps({"in_scope": first_choice_request or (
            format_case != "production_retest" and context.get("previous_user_text") == first
        )}), None

    scope_model = AsyncMock(side_effect=classify_scope)
    monkeypatch.setattr("app.services.scope_guard.openai_chat", scope_model)
    answer_model = AsyncMock(side_effect=[(json.dumps({"reply": table}), None), (json.dumps({"reply": advice}), None)])
    monkeypatch.setattr("app.services.assistant_core.openai_chat", answer_model)
    monkeypatch.setattr("app.services.chat_context_service.extract_facts", AsyncMock(return_value={"facts": {}}))
    monkeypatch.setattr("app.services.chat_context_service.update_summary", AsyncMock(return_value=""))
    wire(monkeypatch, api, app=app)

    async def check():
        actor = int(uuid.uuid4().hex[:12], 16)
        other_actor = int(uuid.uuid4().hex[:12], 16)
        fsm = context(actor)
        first_msg, second_msg = message(first, mid=1, actor=actor), message(revision, mid=2, actor=actor)
        scope = f"tg:{actor}:new:0"
        await brand(mvp_database, actor, CONTEXT)
        try:
            await flow.receive(first_msg, fsm)
            assert table in text_sent(first_msg)
            await flow.receive(second_msg, fsm)
            assert [call.args[0] for call in second_msg.answer.call_args_list] == ["⏳ Выполняю запрос…", advice]
            await flow.receive(second_msg, fsm)
            assert second_msg.answer.await_count == 2
            assert classifier.await_count == answer_model.await_count == 2
            if format_case == "production_retest":
                scope_model.assert_not_awaited()
            elif format_case == "without_heading":
                scope_model.assert_awaited_once()
                assert json.loads(scope_model.call_args.kwargs["messages"][1]["content"]) == {
                    "user_text": revision, "previous_user_text": first,
                }
            second_packet = answer_model.call_args.kwargs["messages"][1]["content"].removeprefix("INPUT_JSON:\n")
            expected = [("user", first), ("assistant", table), ("user", revision), ("assistant", advice)]
            assert json.loads(second_packet)["last_messages"] == [
                {"role": role, "text": text} for role, text in expected[:-1]
            ]
            async with mvp_database() as db:
                persisted = (await db.execute(select(Message.role, Message.text)
                    .where(Message.user_id == scope).order_by(Message.id))).all()
                assert persisted == expected
                owner = await db.scalar(select(User.id).where(User.telegram_id == actor))
                rows = (await db.scalars(select(MarketingRun).where(MarketingRun.user_id == owner))).all()
                assert sorted(row.workflow_type for row in rows) == ["chat_execution.v1"] * 2 + ["copilot_execution.v1"] * 2
            await ProjectContextService(mvp_database, ProjectHistoryService(mvp_database)).switch(actor, actor, 0)
            new_turn = message(revision, mid=3, actor=actor)
            await fsm.update_data(navigation_assembled={"message_id": 3, "text": revision, "context_version": 1})
            await flow.receive(new_turn, fsm)
            assert "пришлите уточнённый запрос" in text_sent(new_turn)
            assert answer_model.await_count == 2
            if format_case in {"production_retest", "choose_prior_option"}:
                await brand(mvp_database, other_actor, CONTEXT)
                foreign_turn = message(revision, mid=1, actor=other_actor)
                await flow.receive(foreign_turn, context(other_actor))
                assert "пришлите уточнённый запрос" in text_sent(foreign_turn)
                assert answer_model.await_count == 2
                if format_case == "production_retest":
                    scope_model.assert_not_awaited()
        finally:
            async with mvp_database() as db, db.begin():
                await db.execute(delete(Message).where(Message.user_id == scope))
                await db.execute(delete(Conversation).where(Conversation.user_id == scope))
            await remove_actor(mvp_database, actor)
            await remove_actor(mvp_database, other_actor)

    asyncio.run(check())


@pytest.mark.parametrize("limited", [False, True])
def test_telegram_strategy_duplicate_jobs_worker_status_foreign_owner(mvp_database, monkeypatch, limited):
    async def check():
        actor = int(uuid.uuid4().hex[:12], 16)
        site = analyzer()
        original = site.analyze
        async def analyze(text, *args, **kwargs):
            if limited and "competitor2.example" in text:
                return SimpleNamespace(url_summaries=[{"ok": False, "url": text, "error": "private-provider-detail"}])
            return await original(text, *args, **kwargs)
        site.analyze = analyze
        api = configured(mvp_database, IntentKind.MARKETING_STRATEGY,
            module_model=StrategyModel(use_parents=True), analyzer=site)
        calls = wire(monkeypatch, api)
        await brand(mvp_database, actor, CONTEXT)
        try:
            fsm = context(actor)
            msg = message("Собери стратегию https://competitor1.example https://competitor2.example", actor=actor)
            await flow.receive(msg, fsm)
            await click(fsm, msg, "competitor", "one", actor)
            await click(fsm, msg, "competitor", "two", actor)
            assert "Начал собирать стратегию" in text_sent(msg)
            saved = (await fsm.get_data())["copilot_run"]
            rid = saved["run_id"]
            run, jobs, _ = await graph_state(mvp_database, rid)
            before_ids = {j.job_id for j in jobs}
            assert len(before_ids) == 2
            # Same Telegram update is suppressed locally; backend independently
            # replays the exact HTTP request if delivery is retried by transport.
            await flow.receive(msg, fsm)
            replay = await flow.client.execute(actor, calls[0])
            assert replay.run_id == rid
            assert {j.job_id for j in (await graph_state(mvp_database, rid))[1]} == before_ids
            queued = message(actor=actor)
            await flow.status(queued, actor, rid)
            assert "поставлен в работу" in text_sent(queued)
            for _ in range(12):
                if (await graph_state(mvp_database, rid))[0].status in {"completed", "completed_with_limitations", "blocked", "failed"}:
                    break
                assert await ModuleGraphWorker(api.copilot.graph_service).once()
            result = message(actor=actor)
            cb = SimpleNamespace(data=flow.run_callback(rid), from_user=SimpleNamespace(id=actor), message=result, answer=AsyncMock())
            await check_status(cb)  # Does not need original in-memory FSM.
            text = text_sent(result)
            assert "Стратегический диагноз" in text and "Условия пересмотра" in text and "Эксперименты" in text
            assert ("1 из 2" if limited else "2 из 2") in text
            if limited:
                assert "Анализ одного из конкурентов недоступен" in text
            assert "private-provider-detail" not in text
            foreign = message(actor=actor + 1)
            cb.from_user.id, cb.message = actor + 1, foreign
            await check_status(cb)
            assert text_sent(foreign) == "Результат не найден."
        finally:
            await remove_actor(mvp_database, actor)
    asyncio.run(check())


def test_telegram_owned_site_confirmation_uses_persisted_snapshot(mvp_database, monkeypatch):
    async def check():
        actor = int(uuid.uuid4().hex[:12], 16)
        feature = "Automatic appointment reminders are included."
        page = {"ok": True, "url": OWN, "final_url": OWN, "title": "Acme",
                "main_text_excerpt": "\n".join([PRODUCT, feature, AUDIENCE, PRICE, LEADER])}
        site = SimpleNamespace(analyze_url=AsyncMock(return_value=SimpleNamespace(url_summaries=[page])))
        extractor = AsyncMock(return_value=extraction([
            observation(SnapshotField.PRODUCT, PRODUCT), observation(SnapshotField.FEATURES, feature),
            observation(SnapshotField.AUDIENCE, AUDIENCE),
            observation(SnapshotField.PRICING, PRICE), observation(SnapshotField.POSITIONING, LEADER),
        ]))
        api = configured(mvp_database, IntentKind.MARKETING_STRATEGY, owned_analyzer=site, extractor=extractor,
                         module_model=StrategyModel(use_parents=True))
        backend_app = application(api)
        calls = wire(monkeypatch, api, app=backend_app)
        # Strategy needs confirmed truth, but no customer job or alternative.
        await brand(mvp_database, actor, {"business_goal": "Increase bookings"})
        try:
            fsm, msg = context(actor), message(f"Собери стратегию {OWN}", actor=actor)
            await flow.receive(msg, fsm)
            msg.answer.reset_mock()
            await click(fsm, msg, "own", "own", actor)
            msg.answer.assert_awaited_once()
            block = text_sent(msg)
            assert "Нашёл сведения о вашем бизнесе:" in block
            assert block.count("Источник:") == 1 and block.count(OWN) == 1
            buttons = [b.text for row in msg.answer.call_args.kwargs["reply_markup"].inline_keyboard for b in row]
            assert buttons == ["Всё актуально", "Исправить сведения", "Отмена"]
            pending = (await fsm.get_data())["copilot_pending"]
            assert "customer_job_or_need" not in pending["fields"]
            assert "relevant_alternative" not in pending["fields"]
            displayed_ids = pending["displayed_statement_ids"]
            candidates = pending["owned"]["candidates"]
            assert len(displayed_ids) == 2
            assert displayed_ids == [c["statement_id"] for c in candidates]
            assert [line for line in block.splitlines() if line.startswith("• ")] == [
                "• " + " ".join(c["statement"].split()) for c in candidates]
            assert all(term not in block for term in ("SITE_CLAIM", "CONFIRMED_BUSINESS_FACT",
                "statement_id", "snapshot_id", "product_truth", *displayed_ids, pending["owned"]["snapshot_id"]))
            snapshot_id = pending["owned"]["snapshot_id"]
            # Replace backend composition after preview and make reacquisition fail.
            restarted_site = SimpleNamespace(analyze_url=AsyncMock(side_effect=AssertionError("confirmation must not fetch")))
            restarted_extractor = AsyncMock(side_effect=AssertionError("confirmation must not extract"))
            restarted = configured(mvp_database, IntentKind.MARKETING_STRATEGY,
                owned_analyzer=restarted_site, extractor=restarted_extractor,
                module_model=StrategyModel(use_parents=True))
            backend_app.state.copilot_api = restarted
            confirmation_click = await click(fsm, msg, "confirm", "confirm", actor)
            assert calls[-1].confirmation.snapshot_id == snapshot_id
            assert calls[-1].confirmation.statement_ids == displayed_ids
            assert calls[-1].confirmation.confirmed is True
            assert calls[-1].confirmation.reference.startswith("tg-confirm:")
            await flow.callback_action(confirmation_click, fsm)
            assert len(calls) == 2
            assert "устарело" in confirmation_click.answer.call_args.args[0]
            assert site.analyze_url.await_count == extractor.await_count == 1
            assert "Начал собирать стратегию" in text_sent(msg)
            assert (await fsm.get_data())["copilot_pending"] is None
            assert len({p.request_key for p in calls}) == 1
            assert calls[-1].confirmation.confirmed is True
            assert all(p.context.customer_job_or_need is None and p.context.relevant_alternative is None
                       for p in calls)
            restarted_site.analyze_url.assert_not_awaited()
            restarted_extractor.assert_not_awaited()
            rid = (await fsm.get_data())["copilot_run"]["run_id"]
            async with mvp_database() as session:
                plan = await session.get(OrchestrationPlanRecord, (rid, 1))
                assert plan.registry_version == "1.3.0"
            for _ in range(3):
                assert await ModuleGraphWorker(restarted.copilot.graph_service).once()
            result = message(actor=actor)
            await flow.status(result, actor, rid)
            assert "Стратегический диагноз" in text_sent(result) and "Эксперименты" in text_sent(result)
        finally:
            await remove_actor(mvp_database, actor)
    asyncio.run(check())
