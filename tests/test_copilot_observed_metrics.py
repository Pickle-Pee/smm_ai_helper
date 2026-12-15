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
])
def test_no_cross_cohort_or_undefined_value(message):
    result = run(service(IntentKind.LEAD_FUNNEL_CALCULATION), message)
    assert result.kind is ResultKind.NEEDS_INPUT
    assert not {"budget", "cpl", "cpc", "traffic"}.intersection(*result.clarification.alternatives[:1])
