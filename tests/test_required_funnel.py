"""Independent expectations at the strategy compiler and direct calculator boundaries."""
import asyncio
from unittest.mock import AsyncMock

import pytest

from app.marketing_copilot import ContextEntry, IntentKind
from app.marketing_copilot.application_contracts import CopilotRequest, ResultKind
from app.marketing_copilot.factory import build_marketing_copilot_service
from app.marketing_copilot.presentation import calculation_presentation, clarification_actions
from app.marketing_orchestrator.strategy import requested_calendar_weeks, strategy_funnel_report
from app.marketing_tools.actual_funnel import FunnelMetric as M
from app.marketing_tools.lead_funnel import LeadFunnelCalculator
from app.module_registry import ModuleId
from bot.copilot_contracts import ObservedCalculation
from tests.test_copilot_application import intent_model
from tests.test_strategy_builder import strategy_context, strategy_executors

BOOK = "Прошлый месяц по одному платному каналу: 24 000 ₽ расходов и 40 записей, из них 30 состоявшихся визитов."
WEB = "Предыдущий поток: 250 регистраций на вводный вебинар, 100 участников и 20 покупок от этих участников."
PILOT = "Пилот за 8 недель: 16 запросов, 8 оценок стоимости, 4 оплаченных заказа среди этих 8 оценок."
COST = "Посчитай стоимость записи."
BOTH = "Построй план с метриками записи и состоявшегося визита. Посчитай их прошлую стоимость."
MANY = "Март 2026, канал VK: 1200,01 ₽ расходов, 2 записи.\nАпрель 2026, канал TG: 160 USD расходов, 3 записи."


def strategy(task, history, *, proposal=(), excerpt=None, clarify=False, calendar=None):
    graph = AsyncMock(executors=strategy_executors())
    service = build_marketing_copilot_service(
        intent_model=intent_model(IntentKind.MARKETING_STRATEGY, requested_output=task,
                                  funnel_metrics=proposal, actual_funnel=excerpt),
        executor_registry=graph.executors, graph_service=graph, registry_version="1.3.0", experiments_enabled=False,
    )
    text = f"{task}\nИсходные метрики: {history}"
    result = asyncio.run(service.execute(CopilotRequest(
        actor_id=1, request_id="offline", message=text,
        current_request=tuple(ContextEntry(f.label, f) for f in strategy_context().known_facts),
    )))
    if clarify:
        assert result.kind == ResultKind.NEEDS_INPUT
        graph.start_compiled_run.assert_not_called()
        assert "Уточните" in clarification_actions(result.clarification, text)[0]
        return
    assert result.kind == ResultKind.WORKFLOW_STARTED
    nodes = graph.start_compiled_run.await_args.kwargs["plan"].nodes
    packet = next(n.context_packet for n in nodes if n.module_id == ModuleId.VIRTUAL_CMO)
    assert requested_calendar_weeks(packet) == calendar
    return "\n".join(strategy_funnel_report(packet))


def test_launch_horizon_survives_omission_without_inventing_a_funnel():
    history = "Продаж до запуска не было. Есть 12 ответов знакомых."
    assert not strategy("Построй план запуска на 4 недели. Дай три гипотезы позиционирования.", history, calendar=4)
    assert not strategy("Построй план запуска.\nБюджет: 50000 ₽ на 4 недели.", history)
    assert not strategy("Не составляй план запуска на 4 недели.", history)


@pytest.mark.parametrize("partial", [False, True])
@pytest.mark.parametrize("task,history,first,expected", [
    (BOTH, BOOK, M.COST_PER_BOOKING, ("600 ₽ (24000 ₽ ÷ 40)", "800 ₽ (24000 ₽ ÷ 30)")),
    ("Покажи, как использовал исходную воронку.", WEB, M.REGISTRATION_TO_ATTENDANCE,
     ("40% (100 ÷ 250", "20% (20 ÷ 100")),
    ("Дай план проверки альтернатив и воронку с учётом выездов.", PILOT, M.INQUIRY_TO_ESTIMATE,
     ("50% (8 ÷ 16", "50% (4 ÷ 8")),
    ("Предложи отдельные сообщения для двух аудиторий и план пилота с воронкой.", PILOT,
     M.INQUIRY_TO_ESTIMATE, ("50% (8 ÷ 16", "50% (4 ÷ 8")),
])
def test_required_transitions_survive_omissions(task, history, first, expected, partial):
    text = strategy(task, history, proposal=(first,) if partial else (), excerpt=history if partial else None)
    assert text.count("÷") == 2 and all(value in text for value in expected)


@pytest.mark.parametrize("task,history,expected", [
    ("Рассчитай общую конверсию.", WEB, ("8% (20 ÷ 250",)),
    ("Дай воронку и общую конверсию.", WEB, ("40% (100 ÷ 250", "20% (20 ÷ 100", "8% (20 ÷ 250")),
    ("Посчитай конверсию из запроса в оплаченный заказ.", PILOT, ("25% (4 ÷ 16",)),
    ("Посчитай конверсию записи в визит.", BOOK, ("75% (30 ÷ 40",)),
    ("Посчитай стоимость визита.", BOOK, ("800 ₽ (24000 ₽ ÷ 30",)),
    ("Покажи воронку и стоимость каждого этапа.",
     "Март: 1000 EUR расходов, 40 заявок, 20 записей, 16 визитов, 8 продаж.",
     ("25 EUR (", "50 EUR (", "62.5 EUR (", "125 EUR (", "50% (", "80% (", "50% (8 ÷ 16")),
    (COST, "Прошлый месяц: 0 ₽ расходов, 2 записи.", ("0 ₽ (0 ₽ ÷ 2",)),
])
def test_only_requested_metrics(task, history, expected):
    text = strategy(task, history)
    assert text.count("÷") == len(expected) and all(value in text for value in expected)


@pytest.mark.parametrize("task", ["Дай план на месяц.", "Не считай стоимость записи.", "Предложи KPI стоимости записи."])
def test_no_implicit_cost(task):
    assert "÷" not in strategy(task, BOOK)
    assert "÷" not in strategy(task, BOOK, proposal=(M.COST_PER_VISIT,), excerpt=BOOK)


def test_model_cannot_invent_an_unrequested_webinar_conversion():
    assert "÷" not in strategy("Напиши сообщение для регистрации.", WEB,
                               proposal=(M.REGISTRATION_TO_PURCHASE,), excerpt=WEB)


@pytest.mark.parametrize("negative", ["но не включай воронку", "не добавляй воронку", "без воронки", "исключи воронку"])
def test_pilot_plan_can_explicitly_exclude_a_funnel(negative):
    task = f"Предложи план пилота, {negative}."
    assert not strategy(task, PILOT, proposal=(M.INQUIRY_TO_ESTIMATE,), excerpt=PILOT)
    assert not strategy(task, PILOT)


def test_mention_of_known_conversion_does_not_authorize_model_cost():
    task = "Дай план продвижения. Конверсия уже известна.\nОграничения: не считай стоимость визита."
    assert "÷" not in strategy(task, BOOK, proposal=(M.COST_PER_VISIT,), excerpt=BOOK)


@pytest.mark.parametrize("history", [
    "Прошлый месяц: 100 ₽ расходов.", "Прошлый месяц: 100 ₽ расходов, 0 записей.",
    "Прошлый месяц: 100 ₽ расходов и 2 записи, 3 визита.",
    "Прошлый месяц: 100 ₽ расходов и 2 записи, 4 записи.",
    "Март: 100 ₽ расходов.\nАпрель: 4 записи.",
    "Март, канал VK: 100 ₽ расходов.\nМарт, канал TG: 4 записи.",
    "Март: 100 ₽ расходов, 4 записи.\nМарт: 50 ₽ расходов, 2 записи.",
    "Следующий месяц: 100 ₽ расходов, 4 записи.",
    "Прошлый месяц: 100 ₽ расходов, 4 записи по другому каналу.",
])
def test_clarify_before_dispatch(history):
    strategy(COST, history, clarify=True)


def test_one_model_excerpt_cannot_disambiguate_or_truncate():
    strategy(COST, BOOK + "\nПрошлый квартал: 110 ₽ расходов, 2 записи.", excerpt=BOOK,
             proposal=(M.COST_PER_BOOKING,), clarify=True)
    strategy("Посчитай конверсию.", WEB, clarify=True)


def test_two_independent_channels_and_periods():
    task = "Посчитай стоимость записи по каждому каналу."
    report = strategy(task, MANY)
    assert "Март 2026, канал VK" in report and "Апрель 2026, канал TG" in report
    assert "600.01 ₽ (1200.01 ₽ ÷ 2)" in report and "53.33 USD (160 USD ÷ 3)" in report
    assert report.count("÷") == 2
    raw = LeadFunnelCalculator().calculate_message(task + "\n" + MANY)
    web = calculation_presentation(raw)
    telegram = ObservedCalculation.model_validate_json(web.model_dump_json())
    assert list(web.outputs.values()) == ["1200,01/2 = 600,01 ₽", "160/3 = 53,33 USD"]
    assert telegram.outputs == web.outputs and len(telegram.row_order) == 2


@pytest.mark.parametrize("task,history", [
    ("Посчитай общую конверсию.", "Март: 100 ₽ расходов."),
    ("Посчитай стоимость записи в апреле.", "Март: 100 ₽ расходов, 5 записей."),
    ("Посчитай стоимость записи в когорте Б.", "Март, когорта А: 100 ₽ расходов, 5 записей."),
    ("Посчитай стоимость записи по каналу Поиск.", "Март, канал РСЯ: 100 ₽ расходов, 5 записей."),
    (COST + " Только за апрель.", "Март: 100 ₽ расходов, 5 записей."),
    (COST + " Только за 2026-04.", "2026-03: 100 ₽ расходов, 5 записей."),
    (COST, BOOK + " Эти данные гипотетические."),
    (COST, BOOK + " Это пример."),
    (COST, BOOK + "\nОграничения: не считай стоимость записи."),
    (COST, BOOK + "\n  Ограничения: не считай стоимость записи."),
    ("Посчитай стоимость визита.", BOOK + " Визиты относятся к другой неделе."),
    (COST + " Только для Яндекса.", "Март, канал VK: 100 ₽ расходов, 5 записей."),
    (COST, BOOK + " Все записи из другого канала."),
    ("Посчитай стоимость квалифицированной заявки.", "Март: 100 ₽ расходов, 12 заявок, 4 квалифицированные заявки."),
    ("Посчитай конверсию из визита в оплату.", "Март: 20 сессий, 5 оплаченных заказов."),
])
def test_no_scope_substitution(task, history):
    strategy(task, history, clarify=True)


@pytest.mark.parametrize("task,history,expected", [
    ("Посчитай общую конверсию воронки.", WEB, "8% (20 ÷ 250"),
    ("Какова общая конверсия?", WEB, "8% (20 ÷ 250"),
    ("Посчитай конверсию из запроса в оценку стоимости.", PILOT, "50% (8 ÷ 16"),
    ("Посчитай конверсию только из регистрации в участие.", WEB, "40% (100 ÷ 250"),
    ("Посчитай стоимость записи без расчёта конверсии.", BOOK, "600 ₽"),
    (COST + " Конверсия уже известна.", BOOK, "600 ₽"),
    (COST, BOOK + "\nОграничения: не считай стоимость визита.", "600 ₽"),
    (COST + " Только за апрель.", MANY, "53.33 USD"),
    ("Посчитай стоимость записи по каналу VK.", MANY, "600.01 ₽"),
    ("Посчитай конверсию записи в визит. Не считай стоимость записи.", BOOK, "75%"),
    ("Посчитай конверсию из оплаты в возврат.", "Март: 20 сессий, 5 оплаченных заказов, 2 возврата из этих заказов.", "40%"),
])
def test_one_requested_metric(task, history, expected):
    report = strategy(task, history)
    assert report.count("÷") == 1 and expected in report


def test_direct_scope_precision_and_replacement():
    assert "400.0033 ₽" in strategy(COST + " Округли до 4 знаков.", "Март: 1200,01 ₽ расходов, 3 записи.")
    calc = LeadFunnelCalculator()
    text = COST + " Округли до 4 знаков.\nМарт: 1200,01 ₽ расходов, 3 записи."
    assert calc.calculate_message(text).rows[0][1] == "1200,01/3 = 400,0033 ₽"
    latest = text + "\n\nУточнение пользователя:\nВместо плана рассчитай конверсию: 10 из 100."
    assert [value for _, value in calc.calculate_message(latest).rows] == ["10/100 × 100 = 10%"]


@pytest.mark.parametrize("excerpt", [None, *MANY.splitlines()])
def test_no_historical_spend_can_become_a_current_budget(excerpt):
    from app.marketing_copilot.strategy_evidence import ResourceQuote, StrategyEvidence

    evidence = StrategyEvidence(budget=(ResourceQuote(source=MANY.splitlines()[1], quantity="160 USD"),))
    result = evidence.resolve("Рассчитай стоимость записи по каждому каналу.\n" + MANY, excerpt)
    assert result.resources.budget is None and not result.missing
