"""Strategy deliverables remain required through compilation, persistence and Telegram."""
import asyncio
import uuid
from sqlalchemy import select
import pytest

from app.marketing_copilot.api_contracts import Post, RunStatus
from app.marketing_copilot.application_contracts import CopilotRequest, ResultKind
from app.marketing_copilot.context_resolver import ContextEntry
from app.marketing_copilot.contracts import IntentKind
from app.marketing_copilot.factory import build_marketing_copilot_service
from app.marketing_copilot.run_reader import GraphRunReader
from app.marketing_tools.actual_funnel import FunnelMetric
from app.models import OrchestrationPlanRecord, User
from app.orchestration_runtime.serialization import plan_from_json
from app.orchestration_runtime.contracts import optional
from app.orchestration_runtime.service import GraphExecutionService
from bot.copilot_contracts import RunResponse
from bot.copilot_rendering import run as render_run
from tests.postgresql_support import mvp_database
from tests.test_copilot_application import intent_model
from tests.test_graph_postgresql import cleanup, state
from tests.test_strategy_builder import StrategyModel, strategy_context, strategy_executors
from tests.test_strategy_builder_postgresql import drain


DENTISTRY_ACTUALS = ("Прошлый месяц по одному платному каналу: "
                     "24 000 ₽ расходов и 40 записей, из них 30 состоявшихся визитов.")
DENTISTRY_MESSAGE = ("Построй план продвижения на месяц с бюджетом и метриками записи и состоявшегося визита. "
                     "Посчитай их прошлую стоимость и предложи критерий остановки теста.")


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


@pytest.mark.parametrize(("horizon", "ready_post", "roadmap_size", "actuals", "status"), [
    ("8 недель", True, 8, False, RunStatus.COMPLETED),
    ("8 недель", True, 3, False, RunStatus.FAILED),
    ("three weeks", False, 3, False, RunStatus.COMPLETED),
    (None, True, 1, False, RunStatus.COMPLETED),
    (None, False, 1, False, RunStatus.COMPLETED),
    (None, False, 1, True, RunStatus.COMPLETED),
])
def test_strategy_deliverables(mvp_database, horizon, ready_post, roadmap_size, actuals, status):
    async def exercise():
        model = StrategyModel(use_parents=True)

        def output(raw, data):
            for statement in raw["outputs"]:
                if statement["output_name"] == "roadmap":
                    assert data.get("requested_calendar_weeks") == (
                        8 if horizon == "8 недель" else 3 if horizon else None)
                    statement["items"] = WEEKS[:roadmap_size]
        model.change = output
        executors = strategy_executors(model)
        graph = GraphExecutionService(mvp_database, executors=executors)
        async with mvp_database() as session, session.begin():
            user = User(telegram_id=int(uuid.uuid4().hex[:12], 16))
            session.add(user)
            await session.flush()
            owner, actor = user.id, user.telegram_id
        message = "Предложи позиционирование и органический план"
        if horizon:
            message += f" на {horizon} при 3 часах в неделю."
        if ready_post:
            message += " Напиши короткий образовательный пост и определи квалифицированную заявку."
        if actuals:
            message = f"{DENTISTRY_MESSAGE}\nБюджет: 60 000 ₽ на месяц.\nИсходные метрики: {DENTISTRY_ACTUALS}"
        copilot = build_marketing_copilot_service(
            intent_model=intent_model(IntentKind.MARKETING_STRATEGY, requested_output=message,
                ready_post_requested=ready_post, calendar_horizon=horizon,
                funnel_metrics=(FunnelMetric.COST_PER_BOOKING, FunnelMetric.COST_PER_VISIT) if actuals else (),
                actual_funnel=DENTISTRY_ACTUALS if actuals else None),
            executor_registry=executors, graph_service=graph, registry_version="1.3.0", experiments_enabled=False,
        )
        context = strategy_context()
        response = await copilot.execute(CopilotRequest(actor_id=owner, request_id=uuid.uuid4().hex,
            message=message, current_request=tuple(ContextEntry(f.label, f) for f in context.known_facts)))
        assert response.kind is ResultKind.WORKFLOW_STARTED
        run_id = response.workflow.run_id
        try:
            async with mvp_database() as session:
                saved = await session.scalar(select(OrchestrationPlanRecord).where(OrchestrationPlanRecord.run_id == run_id))
                plan = plan_from_json(saved.compiled_plan_json)
            creator = [node for node in plan.nodes if node.node_id == "creator"]
            assert bool(creator) == ready_post
            if ready_post:
                assert not optional(creator[0])
            await drain(graph, mvp_database, run_id)
            _, _, artifacts = await state(mvp_database, run_id)
            public = await GraphRunReader(mvp_database, graph).get(actor, run_id)
            assert public.status is status
            if status is RunStatus.FAILED:
                assert not any(a.step in {"virtual_cmo", "creator"} for a in artifacts)
                return
            assert public.strategy is not None
            expected = ([f"Неделя {week}. {action}" for week, action in enumerate(WEEKS[:roadmap_size], 1)]
                        if horizon else WEEKS[:roadmap_size])
            assert public.strategy.roadmap.items == expected
            posts = [detail for detail in public.details if isinstance(detail, Post)]
            assert bool(posts) == ready_post
            if ready_post:
                assert posts[0].body == "Use the supplied product to prepare your content."
                assert any(a.step == "creator" for a in artifacts)
            rendered = " ".join(render_run(RunResponse.model_validate_json(public.model_dump_json())))
            assert all(item in rendered for item in expected)
            assert all(post.body in rendered for post in posts)
            if actuals:
                assert "Стоимость записи — 600 ₽" in rendered
                assert "Стоимость состоявшегося визита — 800 ₽" in rendered
                assert "60000 ₽" not in rendered
            else:
                assert not public.strategy.funnel_report
        finally:
            await cleanup(mvp_database, run_id, owner)

    asyncio.run(exercise())
