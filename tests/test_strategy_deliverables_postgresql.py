"""Strategy deliverables remain required through compilation, persistence and Telegram."""
import asyncio
import json
import uuid
from sqlalchemy import delete, select
import pytest

from app.marketing_copilot.api_contracts import Post, RunStatus
from app.marketing_copilot.application_contracts import CopilotRequest, ResultKind
from app.marketing_copilot.context_resolver import ContextEntry
from app.marketing_copilot.contracts import IntentKind
from app.marketing_copilot.factory import build_marketing_copilot_service
from app.marketing_copilot.run_reader import GraphRunReader
from app.marketing_copilot.mentor import CaseMentorService
from app.marketing_copilot.orchestrator_adapter import explicit_calendar_weeks
from app.marketing_orchestrator.strategy import (
    explicit_audience_message_count, requested_audience_message_count, requested_post_variant_count,
    requested_visual_brief,
)
from app.marketing_tools.actual_funnel import FunnelMetric
from app.models import MarketingRun, OrchestrationPlanRecord, User
from app.orchestration_runtime.serialization import plan_from_json
from app.orchestration_runtime.contracts import optional
from app.orchestration_runtime.service import GraphExecutionService
from bot.copilot_contracts import RunResponse
from bot.copilot_rendering import run as render_run
from tests.postgresql_support import mvp_database
from tests.test_copilot_application import intent_model
from tests.test_marketing_copilot import intent
from tests.test_graph_postgresql import cleanup, state
from tests.test_strategy_builder import StrategyModel, strategy_context, strategy_executors
from tests.test_strategy_builder_postgresql import drain


OFFER_PILOT = "Пилот за 8 недель: 16 запросов, 8 оценок стоимости, 4 оплаченных заказа среди этих 8 оценок."
DENTISTRY_ACTUALS = ("Прошлый месяц по одному платному каналу: "
                     "24 000 ₽ расходов и 40 записей, из них 30 состоявшихся визитов.")
DENTISTRY_MESSAGE = ("Построй план продвижения на месяц с бюджетом и метриками записи и состоявшегося визита. "
                     "Посчитай их прошлую стоимость и предложи критерий остановки теста.")


@pytest.mark.parametrize("with_posts", [False, True])
def test_requested_visual_brief_is_saved_and_presented_without_provider_replay(mvp_database, with_posts):
    async def exercise():
        text = ("Предложи план продвижения. Дай три поста и один бриф на баннер 4:5."
                if with_posts else "Предложи план продвижения. Посчитай конверсию, предложи бриф на баннер 4:5.")
        variants = [
            "Архив вашей семьи начинается с одной папки.",
            "Разберите старые фотографии вместе с родными.",
            "Соберите цифровую подборку для семейной встречи.",
        ]
        brief = "Формат 4:5. В центре архивная папка рядом с открытым пакетом фотографий."
        model = StrategyModel(use_parents=True)

        def output(raw, data):
            if "post" in raw and with_posts:
                titles = ["Семейный архив", "Фотографии с историей", "Подборка для встречи"]
                raw["post"] = [dict(headline=h, body=b, cta="") for h, b in zip(titles, variants, strict=True)]
            for statement in raw["outputs"]:
                if statement["output_name"] == "visual_briefs":
                    statement["text"] = brief

        model.change = output
        executors = strategy_executors(model)
        graph = GraphExecutionService(mvp_database, executors=executors)
        async with mvp_database() as session, session.begin():
            user = User(telegram_id=int(uuid.uuid4().hex[:12], 16))
            session.add(user)
            await session.flush()
            owner, actor = user.id, user.telegram_id
        service = build_marketing_copilot_service(
            intent_model=intent_model(IntentKind.MARKETING_STRATEGY, requested_output=text),
            executor_registry=executors, graph_service=graph, registry_version="1.3.0", experiments_enabled=False,
        )
        response = await service.execute(CopilotRequest(
            actor_id=owner, request_id=uuid.uuid4().hex, message=text,
            current_request=tuple(ContextEntry(f.label, f) for f in strategy_context().known_facts),
        ))
        assert response.kind is ResultKind.WORKFLOW_STARTED
        run_id = response.workflow.run_id
        try:
            async with mvp_database() as session:
                saved = await session.scalar(select(OrchestrationPlanRecord).where(OrchestrationPlanRecord.run_id == run_id))
                plan = plan_from_json(saved.compiled_plan_json)
            creator = next(node for node in plan.nodes if node.node_id == "creator")
            assert requested_post_variant_count(creator.context_packet) == (3 if with_posts else None)
            assert requested_visual_brief(creator.context_packet)[1] is with_posts
            await drain(graph, mvp_database, run_id)
            before_reads = len(model.calls)
            reader = GraphRunReader(mvp_database, graph)
            first = await reader.get(actor, run_id)
            assert first == await reader.get(actor, run_id)
            assert len(model.calls) == before_reads
            assert first.status is RunStatus.COMPLETED
            posts = [detail for detail in first.details if isinstance(detail, Post)]
            assert (posts[-1].headline, posts[-1].body, posts[-1].cta) == ("Текстовый бриф", brief, "")
            assert len(posts) == (2 if with_posts else 1)
            if with_posts:
                assert all(variant in posts[0].body for variant in variants)
            telegram = " ".join(render_run(RunResponse.model_validate_json(first.model_dump_json())))
            assert brief in telegram
            if with_posts:
                assert all(variant in telegram for variant in variants)
            else:
                assert "Призыв к действию" not in telegram
        finally:
            await cleanup(mvp_database, run_id, owner)

    asyncio.run(exercise())


def test_grounded_pilot_preserves_scope_allocations_and_reads_without_another_call(mvp_database):
    async def exercise():
        channel_request = "Выбери два канала продвижения для пилота."
        calendar_request = "Разложи работу по календарю на две недели."
        statement = "Мой бюджет на запуск — EUR 300, а времени есть три часа каждую неделю."
        period = "На пилот выделяю две недели."
        text = "\n".join((statement, channel_request, period, calendar_request))
        provider_calls = []
        interpreter = intent_model(IntentKind.MARKETING_STRATEGY, requested_output=text)

        async def interpret(**kwargs):
            provider_calls.append("intent")
            raw = json.loads(await interpreter(**kwargs))
            raw["strategy"] = {
                "budget": [{"source": statement, "quantity": "EUR 300"}],
                "weekly_hours": [{"source": statement, "quantity": "три часа каждую неделю"}],
                "calendar_weeks": [{"source": calendar_request, "quantity": "две недели"}],
                "pilot_weeks": [{"source": period, "quantity": "две недели"}],
                "deliverables": [
                    {"kind": "channel_pilot", "source": channel_request, "count": "два канала"},
                    {"kind": "weekly_schedule", "source": calendar_request},
                ],
            }
            return json.dumps(raw)

        model = StrategyModel(use_parents=True)

        def operating_output(raw, data):
            provider_calls.append("module")
            for output in raw["outputs"]:
                if output["output_name"] == "resource_priorities":
                    assert data["requested_pilot_channel_count"] == 2
                    assert data["specified_pilot_weeks"] == 2
                    assert any("300 EUR" in limit for limit in data["operating_limits"])
                    output["items"] = [
                        "Партнёрская рассылка: подготовить приглашение для подписчиков партнёра",
                        "Поисковая реклама: предложить аудит тем, кто уже ищет решение",
                    ]
                if output["output_name"] == "roadmap":
                    output["items"] = ["Партнёрская рассылка: пригласить читателей",
                                       "Поисковая реклама: проверить отклик на аудит"]

        model.change = operating_output
        executors = strategy_executors(model)
        graph = GraphExecutionService(mvp_database, executors=executors)
        async with mvp_database() as session, session.begin():
            user = User(telegram_id=int(uuid.uuid4().hex[:12], 16))
            session.add(user)
            await session.flush()
            owner, actor = user.id, user.telegram_id
        copilot = build_marketing_copilot_service(
            intent_model=interpret, executor_registry=executors, graph_service=graph, registry_version="1.3.0",
            experiments_enabled=False,
        )
        response = await copilot.execute(CopilotRequest(actor_id=owner, request_id=uuid.uuid4().hex, message=text,
            current_request=tuple(ContextEntry(f.label, f) for f in strategy_context().known_facts)))
        assert response.kind is ResultKind.WORKFLOW_STARTED
        run_id = response.workflow.run_id
        try:
            await drain(graph, mvp_database, run_id)
            before_reads = tuple(provider_calls)
            public = await GraphRunReader(mvp_database, graph).get(actor, run_id)
            assert public.status is RunStatus.COMPLETED
            assert public == await GraphRunReader(mvp_database, graph).get(actor, run_id)
            assert tuple(provider_calls) == before_reads and provider_calls.count("intent") == 1
            resources = public.strategy.resource_priorities.text
            assert "Длительность пилота — 2 нед." in resources
            assert "Партнёрская рассылка — 75 EUR, Поисковая реклама — 75 EUR" in resources
            assert all("2.25 ч" in week and "0.75 ч" in week for week in public.strategy.roadmap.items)
            telegram = " ".join(render_run(RunResponse.model_validate_json(public.model_dump_json())))
            assert "Поисковая реклама — 75 EUR" in telegram
            assert all("75 EUR" not in line for line in public.strategy.funnel_report)
        finally:
            await cleanup(mvp_database, run_id, owner)

    asyncio.run(exercise())


WEEKS = [
    "Уточнить критерии подходящей заявки на аудит",
    "Разметить источники входящих запросов",
    "Собрать вопросы аудитории о посадочной странице",
    "Опубликовать разбор типичной ошибки",
    "Подготовить материал о проверке рекламных кампаний",
    "Организовать совместный эфир с партнёром",
    "Сверить отклик с критериями квалификации",
    "Сопоставить затраты времени и число квалифицированных обращений",
]


@pytest.mark.parametrize(("horizon", "ready_post", "roadmap_size", "actuals", "audience_copy", "status"), [
    ("8 недель", True, 8, False, False, RunStatus.COMPLETED),
    ("8 недель", True, 3, False, False, RunStatus.FAILED),
    ("three weeks", False, 3, False, False, RunStatus.COMPLETED),
    (None, True, 1, False, False, RunStatus.COMPLETED),
    (None, False, 1, False, False, RunStatus.COMPLETED),
    ("на месяц", False, 3, True, False, RunStatus.COMPLETED),
    (None, False, 1, False, True, RunStatus.COMPLETED),
])
def test_strategy_deliverables(mvp_database, horizon, ready_post, roadmap_size, actuals, audience_copy, status):
    async def exercise():
        model = StrategyModel(use_parents=True)

        messages = [
            {"audience": "Семьи с архивами", "text": "Сохраните семейную историю в цифровом архиве."},
            {"audience": "Краеведческие кружки", "text": "Подготовьте копии негативов для работы кружка."},
        ]

        def output(raw, data):
            if audience_copy and "post" in raw:
                raw["post"].update(headline="Оцифровка архивов", body=messages, cta="Обсудить выезд")
            for statement in raw["outputs"]:
                if statement["output_name"] == "roadmap":
                    assert data.get("requested_calendar_weeks") == (
                        8 if horizon == "8 недель" else 3 if horizon == "three weeks" else None)
                    statement["items"] = WEEKS[:roadmap_size]
        model.change = output
        executors = strategy_executors(model)
        graph = GraphExecutionService(mvp_database, executors=executors)
        async with mvp_database() as session, session.begin():
            user = User(telegram_id=int(uuid.uuid4().hex[:12], 16))
            session.add(user)
            await session.flush()
            owner, actor = user.id, user.telegram_id
        message = "Предложи позиционирование и понедельный органический план"
        if horizon:
            message += f" на {horizon} при 3 часах в неделю."
        if ready_post:
            message += " Напиши короткий образовательный пост."
        if actuals:
            message = (f"{DENTISTRY_MESSAGE}\nБюджет: 60 000 ₽ на месяц.\n"
                       f"Ограничения: Есть 20 дополнительных окон.\nИсходные метрики: {DENTISTRY_ACTUALS}")
        reported_funnel = DENTISTRY_ACTUALS if actuals else None
        metrics = (FunnelMetric.COST_PER_BOOKING, FunnelMetric.COST_PER_VISIT) if actuals else ()
        if audience_copy:
            message = f"Предложи отдельные сообщения для двух аудиторий и план пилота с воронкой.\n{OFFER_PILOT}"
            reported_funnel = OFFER_PILOT
            metrics = (FunnelMetric.INQUIRY_TO_ESTIMATE, FunnelMetric.ESTIMATE_TO_PAID_ORDER)
        copilot = build_marketing_copilot_service(
            intent_model=intent_model(IntentKind.MARKETING_STRATEGY, requested_output=message,
                ready_post_requested=ready_post, calendar_horizon=horizon,
                funnel_metrics=metrics, actual_funnel=reported_funnel),
            executor_registry=executors, graph_service=graph, registry_version="1.3.0", experiments_enabled=False,
        )
        context = strategy_context()
        if audience_copy:
            from dataclasses import replace
            context = replace(context, known_facts=tuple(
                replace(f, value="Семьи с архивами; Краеведческие кружки") if f.label == "target_or_target_hypothesis" else f
                for f in context.known_facts
            ))
        response = await copilot.execute(CopilotRequest(actor_id=owner, request_id=uuid.uuid4().hex,
            message=message, current_request=tuple(ContextEntry(f.label, f) for f in context.known_facts)))
        assert response.kind is ResultKind.WORKFLOW_STARTED
        run_id = response.workflow.run_id
        try:
            async with mvp_database() as session:
                saved = await session.scalar(select(OrchestrationPlanRecord).where(OrchestrationPlanRecord.run_id == run_id))
                plan = plan_from_json(saved.compiled_plan_json)
            creator = [node for node in plan.nodes if node.node_id == "creator"]
            assert bool(creator) == (ready_post or audience_copy)
            assert message in next(node.objective for node in plan.nodes if node.node_id == "virtual_cmo")
            if creator:
                assert not optional(creator[0])
                assert requested_audience_message_count(creator[0].context_packet) == (2 if audience_copy else None)
            await drain(graph, mvp_database, run_id)
            _, _, artifacts = await state(mvp_database, run_id)
            public = await GraphRunReader(mvp_database, graph).get(actor, run_id)
            assert public.status is status
            if status is RunStatus.FAILED:
                assert not any(a.step in {"virtual_cmo", "creator"} for a in artifacts)
                return
            assert public.strategy is not None
            expected = ([f"Неделя {week}. {action}" for week, action in enumerate(WEEKS[:roadmap_size], 1)]
                        if horizon in {"8 недель", "three weeks"} else WEEKS[:roadmap_size])
            if actuals:
                expected = [f"{label}. {item}" for label, item in zip(
                    ("Начало месяца", "Середина месяца", "Конец месяца"), WEEKS[:3], strict=True)]
            assert public.strategy.roadmap.items == expected
            posts = [detail for detail in public.details if isinstance(detail, Post)]
            assert bool(posts) == (ready_post or audience_copy)
            if posts:
                expected_post = ("\n\n".join(f"{item['audience']}\n{item['text']}" for item in messages)
                                 if audience_copy else "Use the supplied product to prepare your content.")
                assert posts[0].body == expected_post
                assert len(posts) == 1 and any(a.step == "creator" for a in artifacts)
            rendered = " ".join(render_run(RunResponse.model_validate_json(public.model_dump_json())))
            assert all(item in rendered for item in expected)
            if horizon == "8 недель":
                mentor = CaseMentorService(mvp_database, graph)
                explanation = await mentor.explain(actor, run_id)
                assert explanation == await mentor.get(actor, run_id)
                rationale = next(section for section in explanation.sections if section.key == "rationale")
                assert f"Неделя 8. {WEEKS[-1]}" in rationale.paragraphs
            assert all(post.body in rendered for post in posts)
            if actuals:
                assert "Стоимость записи — 600 ₽" in rendered
                assert "Стоимость состоявшегося визита — 800 ₽" in rendered
                assert "12000 ₽" in public.strategy.resource_priorities.text
                assert "48000 ₽" in public.strategy.resource_priorities.text
                assert "600 ₽" in public.strategy.resource_priorities.text
                assert all("12000 ₽" not in item and "48000 ₽" not in item for item in public.strategy.funnel_report)
                assert "12000 ₽" in rendered
                assert public == await GraphRunReader(mvp_database, graph).get(actor, run_id)
            elif audience_copy:
                assert "Конверсия запроса в оценку стоимости — 50%" in rendered
                assert "Конверсия оценки стоимости в оплаченный заказ — 50%" in rendered
                assert public == await GraphRunReader(mvp_database, graph).get(actor, run_id)
            else:
                assert not public.strategy.funnel_report
        finally:
            async with mvp_database() as session, session.begin():
                await session.execute(delete(MarketingRun).where(
                    MarketingRun.run_id == CaseMentorService.companion_id(run_id)))
            await cleanup(mvp_database, run_id, owner)

    asyncio.run(exercise())



@pytest.mark.parametrize(("horizon", "deliverable", "expected"), [
    ("на месяц", "План продвижения на месяц с расчётом", None),
    ("8 недель", "Позиционирование и план лидогенерации", None),
    ("5 недель", "Стратегия вебинара и текст регистрации", None),
    ("на 8 недель", "Органический календарь на восемь недель и пост", 8),
    ("на 15 недель", "Календарь на 15 недель", 15),
])
def test_calendar_is_tied_to_requested_output(horizon, deliverable, expected):
    interpreted = intent(IntentKind.MARKETING_STRATEGY, calendar_horizon=horizon, requested_output=deliverable)
    assert explicit_calendar_weeks(interpreted) == expected


@pytest.mark.parametrize("message,count", [
    ("Предложи отдельные сообщения для двух аудиторий и пилот.", 2),
    ("Draft distinct messages for three segments.", 3),
    ("Составь план продвижения. Напиши разные посты для 2 сегментов.", 2),
    ("Опиши подход к двум аудиториям и предложи идеи для постов.", None),
    ("В прошлый раз попросили написать сообщения для двух аудиторий.", None),
    ("Напиши отдельные сообщения для четырёх аудиторий.", None),
    ("Напиши сообщения для двух аудиторий. Напиши посты для трёх сегментов.", None),
])
def test_audience_message_count_requires_an_explicit_unambiguous_deliverable(message, count):
    assert explicit_audience_message_count(message) == count
