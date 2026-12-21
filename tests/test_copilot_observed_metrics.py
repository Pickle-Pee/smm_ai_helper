"""Observed data is never a request to forecast leads."""
import json

import pytest

from app.marketing_copilot import api_contracts as dto
from app.marketing_copilot.application_contracts import ResultKind
from app.marketing_copilot.contracts import IntentKind
from app.marketing_copilot.presentation import calculation_presentation
from bot import copilot_contracts, copilot_rendering
from tests.test_copilot_application import run, service


def calculate(message):
    result = run(service(IntentKind.LEAD_FUNNEL_CALCULATION), message)
    assert result.kind is ResultKind.DIRECT_RESULT
    wire = dto.DirectResponse(calculation=calculation_presentation(result.direct_result))
    from app.services.web_telegram_archive import copilot_sections
    saved = json.dumps(wire.model_dump(mode='json'), sort_keys=True)
    archive = copilot_sections(dto.DirectResponse.model_validate_json(saved))
    for answer in wire.calculation.outputs.values():
        assert answer in archive[0][1]
    assert dto.DirectResponse.model_validate_json(saved) == wire
    telegram = copilot_contracts.DirectResponse.model_validate_json(saved)
    return "\n".join(copilot_rendering.calculation(telegram.calculation))


@pytest.mark.parametrize("message, expected", [
    ("Сколько стоит один лид, если бюджет 7200 рублей, получено 24 лида?", "300 ₽"),
    ("Расход на продвижение 24 000 ₽, за этот же период получили 40 записей. Сколько стоит запись?", "600 ₽"),
    ("Потратили 450 EUR на рекламу, получив 30 состоявшихся визитов. Покажи деление расходов на визиты.", "15 EUR"),
    ("Киоск: 3 из 10 обращений закончились покупкой. Сколько это в процентах? Покажи 3/10 и итог.", "30%"),
    ("Посчитай CPL: потрачено 0 USD, получено 8 лидов.", "0 USD"),
    ("Рассчитай конверсию: 0 покупок из 12 обращений.", "0%"),
    ("Посчитай стоимость записи: 3600 рублей, 20 лидов, 12 записей.", "300 ₽"),
    ("CPL: 10 лидов и 5 записей, расходы 900 ₽.", "90 ₽"),
    ("CPL: 30 лидов, расходы 72,9 EUR.", "2,43 EUR"),
    ("Получено 12 лидов. Расход 1 800 USD. Посчитай CPL.", "150 USD"),
    ("Conversion: 3 purchases out of 12 leads.", "25%"),
    ("Конверсия в покупку: 12 заявок, 3 покупки.", "25%"),
])
def test_observed_results_survive_transport(message, expected):
    assert expected in calculate(message)


def test_separate_dimensions_and_compound_report():
    report = calculate("3 покупки из 10 обращений; расходы 24 000 ₽, записи 40, визиты 30. "
                       "Дай только три метрики с формулами — конверсию, стоимость записи, стоимость визита.")
    assert report.splitlines() == ["Конверсия: 3/10 × 100 = 30%", "Стоимость записи: 24000/40 = 600 ₽",
                                   "Стоимость визита: 24000/30 = 800 ₽"]


def test_separate_cohorts_and_currencies():
    report = calculate("Посчитай CPL по когортам бренда „Мак 42“. Ноябрь, Самара: потрачено 1200,50 RUB, "
                       "10 лидов. Декабрь, Тбилиси: потрачено 1500000 USD, 3000 лидов. Дай таблицу.")
    assert "Ноябрь, Самара" in report and "120,05 RUB" in report
    assert "Декабрь, Тбилиси" in report and "500 USD" in report
    assert report.count("=") == 2


def test_conversion_chain_has_adjacent_steps_and_overall():
    report = calculate("За месяц 100 посетителей, 30 заявок, 15 записей, 5 покупок. "
                       "Таблица конверсий каждого соседнего этапа и общей конверсии. Округли до двух знаков.")
    for value in ("30/100 × 100 = 30,00%", "15/30 × 100 = 50,00%", "5/15 × 100 = 33,33%", "5/100 × 100 = 5,00%"):
        assert value in report


@pytest.mark.parametrize("message", [
    "Конверсия из обращений: 5 покупок.", "Конверсия: 2 из 0 обращений.",
    "Стоимость записи: 1200 ₽, 0 записей.", "CPL: 200-300 ₽, 2 лида.",
    "CPL: -300 ₽, 2 лида.", "CPL: 200 ₽ или 300 USD, 2 лида.", "CPL: 120 EUR, 3-5 лидов.",
    "CPL: 100 руб., 2 лида в июле и 3 лида в августе.", "CPL: 500 ₽, 1,5 лида.",
    "CPL: расходы за май 500 ₽, в июне получено 4 лида.",
    "Конверсия: в марте 100 посетителей, в апреле 15 заявок.",
    "CPL: цена продукта 300 ₽, 4 лида.",
    "CPL: 200 USD, 3 лида. В июле ещё 2 лида.",
    "CPL: 400 рублей, от 3 до 7 лидов.",
    "Стоимость записи: 900 рублей, 10 визитов.",
    "CPL: 100 EUR, 10 лидов в день, расходы за неделю.",
    "CPL: 500 ₽, 4 лида. Август: 600 USD, число лидов неизвестно.",
    "Конверсия в процентных пунктах: 3 продажи из 12 лидов.",
    "CPL: 12 leads in March, spend 1800 EUR in May.",
    "Конверсия: 10 лидов, продажи: 3 USD.",
])
def test_no_cross_cohort_or_undefined_value(message):
    result = run(service(IntentKind.LEAD_FUNNEL_CALCULATION), message)
    assert result.kind is ResultKind.NEEDS_INPUT
    assert not {"budget", "cpl", "cpc", "traffic"}.intersection(*result.clarification.alternatives[:1])


def test_conversion_by_stage_includes_only_neighbors():
    rows = calculate("Конверсия по этапам воронки: 100 посетителей, 20 заявок, 4 покупки.")
    assert rows.splitlines() == ["посетители → заявки: 20/100 × 100 = 20%", "заявки → покупки: 4/20 × 100 = 20%"]


@pytest.mark.parametrize("period", ["1–7 ноября", "17-21 мая 2026 года", "01.02.2026 – 07.02.2026",
                                     "2026-03-01 — 2026-03-14"])
def test_period_range_is_not_a_count_range(period):
    assert "500/10 = 50 ₽" in calculate(f"За {period} расходы 500 ₽, 10 лидов. Посчитай CPL.")


@pytest.mark.parametrize("message", [
    "Расход 500 ₽. Получено 10 лидов. Посчитай CPL.",
    "Потрачено 500 ₽. 10 лидов. Какая стоимость лида?",
    "Расход за неделю 500 ₽. За этот же период получили 10 лидов. Рассчитай CPL.",
])
def test_one_unambiguous_spend_and_count_in_adjacent_clauses(message):
    assert "500/10 = 50 ₽" in calculate(message)


@pytest.mark.parametrize("message", [
    "Март: расход 500 ₽. Апрель: 10 лидов. Посчитай CPL.",
    "Расход 500 ₽. В соседнем проекте получено 10 лидов. Посчитай CPL.",
    "Расход 500 ₽. Получено 10 лидов. Получено 20 лидов. Посчитай CPL.",
    "Расход 500 ₽. Получено 10–20 лидов в ноябре. Посчитай CPL.",
    "1–7 марта: расходы 500 ₽, 10–15 лидов. Посчитай CPL.",
    "1–7 марта: расходы 500 ₽, 8–14 марта получено 10 лидов. Посчитай CPL.",
    "Общая конверсия: 100 посетителей, 30 заявок и 4–9 покупок.",
])
def test_mixed_and_uncertain_clauses_are_not_combined(message):
    assert run(service(IntentKind.LEAD_FUNNEL_CALCULATION), message).kind is ResultKind.NEEDS_INPUT


@pytest.mark.parametrize("requested", ["Сколько стоит продажа?", "Какова стоимость одной продажи?",
                                         "Сколько стоит регистрация?"])
def test_cost_never_substitutes_the_only_supplied_stage(requested):
    result = run(service(IntentKind.LEAD_FUNNEL_CALCULATION), "Расходы 1000 ₽, 20 лидов. " + requested)
    assert result.kind is ResultKind.NEEDS_INPUT
    assert result.clarification.alternatives == (("observed_count",),)


def test_cost_of_sale_uses_completed_sales_even_with_lead_count():
    report = calculate("Расходы 1000 ₽, 20 лидов и 5 продаж. Сколько стоит продажа?")
    assert report == "Стоимость продажи: 1000/5 = 200 ₽"


@pytest.mark.parametrize("message, expected", [
    ("Конверсия в покупку за неделю: покупок 7, обращений 20. Вычисли 7 ÷ 20 × 100%.", "7/20 × 100 = 35%"),
    ("Посчитай конверсию в заявку: заявок 6, посетителей 30.", "6/30 × 100 = 20%"),
    ("Расходы 1 800 рублей за 9 состоявшихся визитов. Вычисли 1800 / 9 в рублях за визит.", "1800/9 = 200 ₽"),
    ("Расходы 250 EUR за 10 записей. Покажи 250 ÷ 10 в EUR за запись.", "250/10 = 25 EUR"),
    ("Сколько будет стоить заявка при 4500 рублей расходов и 15 заявках?", "4500/15 = 300 ₽"),
    ("Составь стратегию. Бюджет 2000 ₽. Цель 3 записи.\n\nУточнение пользователя:\n"
     "Сколько будет стоить заявка при 3000 ₽ расходов и 6 заявках? Вместо стратегии нужен расчёт.",
     "3000/6 = 500 ₽"),
])
def test_requested_direction_and_unit_in_observed_arithmetic(message, expected):
    assert expected in calculate(message)


@pytest.mark.parametrize("message", [
    "Конверсия в покупку: покупок 7, обращений 20. Вычисли 7 ÷ 40 × 100%.",
    "Конверсия в покупку: покупок 7, обращений 0. Вычисли 7 ÷ 20 × 100%.",
    "Расходы 1800 рублей за 9 визитов. Вычисли 1800 / 0 в рублях за визит.",
    "Расходы 1800 рублей за 9 визитов. Вычисли 1800 / 7 в рублях за визит.",
    "Расходы 1800 рублей за 9 визитов. Вычисли 1800 / 9 в рублях за запись.",
    "Сколько будет стоить заявка при 4500 рублей расходов и 15 покупках?",
])
def test_conflicting_explicit_divisors_and_stage_units_are_not_silently_substituted(message):
    result = run(service(IntentKind.LEAD_FUNNEL_CALCULATION), message)
    assert result.kind is ResultKind.NEEDS_INPUT
    assert not any("cpl" in group for group in result.clarification.alternatives)
