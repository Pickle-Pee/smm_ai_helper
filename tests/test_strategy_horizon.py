"""Sparse and misleading proposals through interpreter, policy and graph compiler."""
import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from app.marketing_copilot import ContextEntry, IntentKind
from app.marketing_copilot.application_contracts import CopilotRequest, ResultKind
from app.marketing_copilot.factory import build_marketing_copilot_service
from app.marketing_orchestrator.strategy import requested_calendar_weeks
from app.orchestration_runtime.serialization import plan_from_json, plan_to_json
from tests.test_copilot_application import intent_model
from tests.test_strategy_builder import strategy_context, strategy_executors


def compile_request(text, *, quote=None, strategy=None, clarify=False):
    model = intent_model(IntentKind.MARKETING_STRATEGY, requested_output="Стратегия", calendar_horizon=quote)
    if strategy is not None:
        model.return_value = json.dumps({**json.loads(model.return_value), "strategy": strategy})
    graph = AsyncMock(executors=strategy_executors())
    service = build_marketing_copilot_service(
        intent_model=model, executor_registry=graph.executors, graph_service=graph,
        registry_version="1.3.0", experiments_enabled=False)
    result = asyncio.run(service.execute(CopilotRequest(
        actor_id=1, request_id="offline", message=text,
        current_request=tuple(ContextEntry(f.label, f) for f in strategy_context().known_facts))))
    model.assert_awaited_once()
    if clarify:
        assert result.kind == ResultKind.NEEDS_INPUT
        graph.start_compiled_run.assert_not_awaited()
        return result.clarification
    assert result.kind == ResultKind.WORKFLOW_STARTED
    plan = graph.start_compiled_run.await_args.kwargs["plan"]
    assert plan_from_json(plan_to_json(plan)) == plan
    return next(node for node in plan.nodes if node.node_id == "virtual_cmo")


@pytest.mark.parametrize("text,weeks", [
    ("Составь план на 4 недели.", 4),
    ("Составьте план на 4 недели с разбивкой по дням.", 4),
    ("Предложи стратегию на 6 недель и два сегмента.", 6),
    ("Нужен восьминедельный органический план.", 8),
    ("Подготовь четырёхнедельный план.", 4),
    ("Сначала обсудим продукт.\nПотом, если получится, предложите план продвижения на семь недель с KPI.", 7),
    ("Учти сезонность и предложи позиционирование и органический план на 8 недель при 3 часах в неделю.", 8),
    ("Продукт: курс на 9 недель.\nИстория за 7 недель.\nПрошу стратегию на пять недель.\nБюджет на 3 недели.", 5),
    ("Предложи план на четыре недели. Нет, лучше на шесть недель.", 6),
    ("Сократи срок плана с восьми до пяти недель.", 5),
    ("Теперь сделай на 3 недели вместо 6 недель.", 3),
    ("План не на 8 недель, а на 4 недели.", 4),
    ("Составь 4-недельный план для локальных чатов.", 4),
    ("Нужны два сегмента с разными триггерами и 4-недельный органический план.", 4),
    ("План на 2 недели. Нужен также календарь на две недели.", 2),
    ("Нужен план продвижения курса на 4 недели обучения.", None),
    ("Мы продавали курс на 5 недель. Построй план продвижения.", None),
    ("Бюджет: 70 000 ₽ на 8 недель. Дай план проверки альтернатив.", None),
    ("Прошлый план на 4 недели провалился. Предложи стратегию.", None),
    ("Не предлагай стратегию на 3 недели.", None),
    ("Клиент написал «Составьте план на 4 недели». Разбери запрос.", None),
    ("План запуска. Цель: получить заявки за 8 недель.", None),
    ("План на месяц. История за 4 недели.", None),
])
def test_request_scope(text, weeks):
    assert requested_calendar_weeks(compile_request(text).context_packet) == weeks


@pytest.mark.parametrize("text", [
    "План на 4 недели или на 6 недель.", "Стратегия на месяц. План на 3 недели.",
    "Сделай план на 4–6 недель.", "Нужен план на четыре или шесть недель.",
])
def test_conflicting_periods_block_dispatch(text):
    assert compile_request(text, clarify=True).alternatives == (("strategy_calendar_weeks",),)


def test_budget_does_not_override_revised_horizon():
    budget = "Бюджет 5000 ₽ на 6 недель."
    for task, expected in [("Составь план.", None), ("Составь план на 3 недели.", 3)]:
        node = compile_request(task + "\n" + budget, quote="6 недель", strategy={
            "budget": [{"source": budget, "quantity": "5000 ₽"}],
            "calendar_weeks": [{"source": budget, "quantity": "6 недель"}]})
        assert requested_calendar_weeks(node.context_packet) == expected


@pytest.mark.parametrize("text,expected", [
    ("Стратегия на квартал.", ("quarter", 1, "stages")),
    ("Стратегия на 1 месяц.", ("month", 1, "stages")),
    ("Дай план на месяц.", ("month", 1, "stages")),
    ("Нужен план на 30 дней.", ("day", 30, "stages")),
    ("Составьте план на 4 недели с разбивкой по дням.", ("week", 4, "daily")),
    ("Понедельный план на 6 недель.", ("week", 6, "weekly")),
    ("План на 8 недель.", ("week", 8, "stages")),
])
def test_horizon_and_detail_are_separate(text, expected):
    packet = compile_request(text).context_packet
    assert [f.value for f in packet.known_facts if f.label == "strategy_calendar_layout"] == [expected]


@pytest.mark.parametrize("reply,expected", [
    ("Бюджет 50000 ₽ на 8 недель.", 4),
    ("Курс длится 8 недель.", 4),
    ("За прошлые 8 недель получили 9 лидов.", 4),
    ("На 6 недель.", 6),
    ("5 недель.", 5),
])
def test_telegram_continuation_does_not_replace_calendar_with_resources(reply, expected):
    text = "Составь план на 4 недели.\nУточнение пользователя:\n" + reply
    assert requested_calendar_weeks(compile_request(text).context_packet) == expected


@pytest.mark.parametrize("text,detail", [
    ("Составь план на месяц. Каждую неделю у меня есть 3 часа.", "stages"),
    ("Составь план на 4 недели. Курс идёт каждый день.", "stages"),
    ("План на 8 недель без разбивки по неделям.", "stages"),
    ("Нужен ежедневный план на 4 недели.", "daily"),
    ("Составь еженедельный план на 5 недель.", "weekly"),
    ("План на 4 недели. Что измерять каждую неделю?", "weekly"),
    ("Распиши план на 4 недели. Разбей по дням.", "daily"),
])
def test_detail_belongs_to_the_requested_plan(text, detail):
    from app.marketing_orchestrator.strategy import calendar_layout
    assert calendar_layout(compile_request(text).context_packet).detail == detail


@pytest.mark.parametrize("text,expected", [
    ("Подготовьте план продвижения в Telegram на 4 недели", 4),
    ("Составь план на 4 недели. Точнее, на 6 недель.", 6),
    ("Составь план на 4 недели, либо на 6 недель", None),
    ("План на 4 недели. Продли его до 8 недель.", 8),
    ("План на 4 недели. Продли курс до 8 недель.", 4),
    ("План на 4 недели. Теперь бюджет 1000 рублей на 2 недели.", 4),
    ("План на 4 недели. Вместо этого составь план на 6 недель.", 6),
    ("Составь план на 4 недели или месяц.", None),
])
def test_scope_and_revision(text, expected):
    if expected is None:
        compile_request(text, clarify=True)
    else:
        assert requested_calendar_weeks(compile_request(text).context_packet) == expected


@pytest.mark.parametrize("text,weeks", [
    ("Составь план на 4 недели. Теперь вместо 4 недель нужно 6 недель.", 6),
    ("Составь план на 4 недели. Передумал, давай на 6 недель.", 6),
    ("Нужна стратегия для нашей кофейни на 6 недель.", 6),
    ("У нас уже есть бюджет и нужен план на 4 недели.", 4),
    ("У нас план на 4 недели уже готов. Нужна только стратегия.", None),
    ("Мы отменили план на 6 недель. Дай стратегию.", None),
    ("Бюджетный план на 6 недель. Нужна стратегия продвижения.", None),
    ("Составь план на 4 недели. Увеличь частоту постов на 2 недели.", 4),
    ("Нужен план продвижения на следующую неделю.", 1),
])
def test_review_counterexamples(text, weeks):
    assert requested_calendar_weeks(compile_request(text).context_packet) == weeks


@pytest.mark.parametrize("text,weeks", [
    ("Уточняю срок: 6 недель.", 6),
    ("Составь на 6 недель план продвижения.", 6),
    ("На 6 недель нужен календарь публикаций.", 6),
    ("План на 6 недель. Составь новый план на 4 недели.", 4),
    ("План на 6 недель.\nУточнение пользователя:\nУчти старый план на 4 недели.", 6),
    ("План на 4 недели. Уточнение пользователя:\nНе на 6 недель, а на 8 недель.", 8),
    ("План на 2 недели. Отмена. Другой срок — 4 недели.", 4),
])
def test_revised_periods(text, weeks):
    from app.marketing_tools.calendar_plan import resolve_calendar
    assert resolve_calendar(text).weeks == weeks


@pytest.mark.parametrize("text", ["Уроки каждый день и нужен план на месяц.", "План на месяц с еженедельным бюджетом."])
def test_periodic_background_is_not_a_detail_request(text):
    from app.marketing_tools.calendar_plan import resolve_calendar
    assert resolve_calendar(text).detail == "stages"


def test_lossy_intake_keeps_weekly_checks():
    from app.marketing_orchestrator.strategy import weekly_measurement_requested
    node = compile_request("Предложи план на 6 недель и объясни, что измерять каждую неделю.")
    assert weekly_measurement_requested(node.objective, node.context_packet)


@pytest.mark.parametrize("subject", ["моего бренда", "бренда «Маяк»", "бренда \"Радиус\""])
def test_web_strategy_template_months_without_interpreter_horizon(subject):
    from app.marketing_orchestrator.strategy import calendar_layout
    text = (f"Разработай стратегию продвижения {subject} на 3 месяца: цели, этапы по месяцам, "
            "каналы, бюджет и метрики. За последние 2 месяца получили 8 запросов.")
    layout = calendar_layout(compile_request(text).context_packet)
    assert layout and layout.labels() == ("Месяц 1", "Месяц 2", "Месяц 3")


@pytest.mark.parametrize("text,count", [
    ("Стратегия на два месяца. Бюджет на три месяца.", 2),
    ("Составь план на 6 месяцев.", 6),
    ("Составь план на 3 месяца. Теперь на пять месяцев.", 5),
    ("Продвигаем курс на 3 месяца. Нужен план.", None),
    ("Нужна стратегия продвижения курса на 3 месяца обучения.", None),
])
def test_months_follow_the_same_scope_rules(text, count):
    from app.marketing_orchestrator.strategy import calendar_layout
    layout = calendar_layout(compile_request(text).context_packet)
    if count is None:
        assert layout is None
    else:
        assert layout and layout.rows == count and layout.labels()[-1] == f"Месяц {count}"


@pytest.mark.parametrize("text", ["План на 2 или 3 месяца.", "План по дням на 2 месяца.", "План на 13 месяцев."])
def test_unclear_monthly_boundaries(text):
    compile_request(text, clarify=True)


@pytest.mark.parametrize("text,count", [
    ("Составь стратегию на следующий месяц.", 1),
    ("План на 3 месяца, но теперь вместо 3 месяцев нужен месяц.", 1),
    ("План на 3 месяца. Измерять каждый день нужно трафик.", 3),
    ("План на три месяца. Теперь на полтора месяца.", None),
])
def test_month_corrections_and_reporting_cadence(text, count):
    from app.marketing_orchestrator.strategy import calendar_layout
    if count is None:
        compile_request(text, clarify=True)
    else:
        layout = calendar_layout(compile_request(text).context_packet)
        assert layout and layout.unit == "month" and layout.count == count
