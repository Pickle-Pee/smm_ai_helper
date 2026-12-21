"""Wave 11.1. Start at the allowlisted calculator, never inject a classification."""
from decimal import Decimal

import pytest

from app.marketing_tools.lead_funnel import LeadFunnelCalculator, ToolInputNeeded
from app.marketing_tools.observed_metrics import ObservationsNeeded
from app.marketing_tools.strategy_resources import StrategyResources, operating_resource_report, strategy_schedule_terms


def calculate(text):
    return LeadFunnelCalculator().calculate_message(text).rows


@pytest.mark.parametrize("text,answer", [
    ("Расход 1 800 USD. Получено 12 лидов. Посчитай CPL.", "1800/12 = 150 USD"),
    ("Получено 12 лидов. Расход 1 800 USD. Посчитай CPL.", "1800/12 = 150 USD"),
    ("CPL: 12 лидов\nПотрачено 1\u202f800 USD.", "1800/12 = 150 USD"),
    ("CPL: расходы 1800 EUR, получено 12 лидов.", "1800/12 = 150 EUR"),
    ("CPL: потрачено 1800 EUR, заявок 12.", "1800/12 = 150 EUR"),
    ("Calculate CPL. Spend 1800 EUR, 12 leads.", "1800/12 = 150 EUR"),
    ("CPL: 12 заявок и 0 ₸ расходов.", "0/12 = 0 ₸"),
    ("CPL: 12 заявок и 180 ₸ расходов.", "180/12 = 15 ₸"),
    ("CPL: 8 лидов, расходы 0,04 GBP.", "0,04/8 = 0,01 GBP"),
    ("Конверсия в покупку: 3 покупки из 12 заявок.", "3/12 × 100 = 25%"),
    ("Конверсия в покупку: 12 заявок, 3 покупки.", "3/12 × 100 = 25%"),
    ("Конверсия в покупку: 3 покупки, 12 заявок.", "3/12 × 100 = 25%"),
    ("Conversion: 3 purchases out of 12 leads.", "3/12 × 100 = 25%"),
    ("Конверсия в процентах: 3 продажи из 12 лидов.", "3/12 × 100 = 25%"),
    ("За март 2024 года 12 лидов, 3 продажи. Посчитай конверсию.", "3/12 × 100 = 25%"),
    ("Конверсия: 4 оплаты из 12 диалогов.", "4/12 × 100 = 33,33%"),
    ("Конверсия: 0 оплат из 12 диалогов.", "0/12 × 100 = 0%"),
], ids=[f"N{i:02}" for i in range(1, 18)])
def test_observed_facts(text, answer):
    (row,) = calculate(text)
    assert row[1] == answer


@pytest.mark.parametrize("text", [
    "CPL: доход 400 ₽, 2 лида.",
    "CPL: выручка 400 ₽, 2 лида.",
    "CPL: прибыль 400 ₽, 2 лида.",
    "CPL: расход 100 ₽, лиды: 5%.",
    "Конверсия: 10 лидов, продажи: 3 %.",
    "Конверсия: 3 EUR из 10 USD.",
    "Конверсия: 3 продажи из 10%.",
    "Конверсия: 3 покупки из 10 лидов, всего 12 лидов.",
    "Конверсия в покупку: 3 заявки из 10 обращений.",
    "CPL: расход в июне 2024 года 100 ₽, в июне 2025 года 10 лидов.",
    "CPL: расходы за прошлый месяц 100 ₽, в этом месяце 10 лидов.",
    "CPL: расходы 100 ₽, минус 10 лидов.",
    "CPL: расходы -100 ₽, 10 лидов.",
    "CPL: расходы 100 ₽, 0 лидов.",
    "CPL: расходы 100 ₽ и 50 USD, 10 лидов.",
    "CPL: не 100 ₽ потратили, 10 лидов.",
    "CPL: 10 лидов. В другом проекте потрачено 100 ₽.",
    "Конверсия в процентных пунктах: 3 продажи из 12 лидов.",
    "Конверсия: 3 продажи из 12 лидов, нет, из 8 лидов.",
    "Conversion: 3 purchases out of 0 leads.",
    "CPL: revenue 1800 EUR, 12 leads.",
    "CPL: 12 leads in March, spend 1800 EUR in May.",
    "CPL: 12 leads this week, spend 1800 EUR last week.",
    "CPL: 12 leads, spend 1800 EUR or 900 GBP.",
    "CPL: 12 leads, spend about 1800 EUR.",
    "Конверсия: 3 продажи из 12 тысяч лидов.",
    "CPL: 900 ₽, заявок 12 тыс.",
], ids=[f"N{i:02}" for i in range(18, 45)])
def test_no_unsupported_or_contradictory_facts(text):
    with pytest.raises(ObservationsNeeded):
        calculate(text)


@pytest.mark.parametrize("text", [
    "Рассчитай CAC. Расход на привлечение 12000 ₽, 20 новых клиентов.",
    "Рассчитай ROAS. Расход на рекламу 12000 ₽, атрибутированная выручка 36000 ₽.",
    "Какой ROMI, если расходы на маркетинг 12000 ₽, инкрементальная валовая прибыль до затрат на маркетинг 18000 ₽?",
    "Какой средний чек? Выручка 30000 ₽, 20 заказов.",
    "Какая маржинальность? Выручка 30000 ₽, прямые затраты 18000 ₽.",
    "Посчитай выручку. Продано 6 штук по 1200 ₽.",
    "Как изменилась выручка? В ноябре 10000 ₽, в декабре 11500 ₽.",
], ids=[f"N{i:02}" for i in range(45, 52)])
def test_no_funnel_result_for_unrelated_finance(text):
    # Keep the forecast rejection. N45–51 now have an observed calculation,
    # whose exact values and chat delivery are checked in test_w113_finance.
    with pytest.raises(ToolInputNeeded, match="explicit_parameters_required"):
        LeadFunnelCalculator().parse(text)
    assert calculate(text)


@pytest.mark.parametrize("windows,expected", [(3, "100"), (1, "33.33"), (2, "66.66"), (18, "500")],
                         ids=["N52", "N53", "N54", "N55"])
def test_historical_cost_rounds_down_only_after_scaling(windows, expected):
    resources = StrategyResources(budget=(Decimal(500), "₽"), booking_capacity=windows)
    history = "Прошлый месяц: 100 ₽ расхода, 3 записи."
    terms = strategy_schedule_terms(resources, history, {"budget_allocation"}, fixed_split=False, pilot_channels=None)
    assert terms.spending_limit == expected
    assert f"потолок — {expected} ₽" in operating_resource_report(resources, history)[0]


@pytest.mark.parametrize("text", [
    "Conversion: 4 leads out of 10 weeks.",
    "Конверсия: 4 заявки из 10 месяцев.",
    "CPL: 10 лидов в неделю, 1000 ₽ в прошлом месяце.",
    "CPL: 10 leads per week, 1000 EUR last month.",
    "CPL: 200 USD, 12 leads in 2024, spend in 2025.",
    "CPL: 200 USD, 12 лидов в 2024 году, расходы за 2025 год.",
    "Конверсия: 3 из 10, то есть 12 заявок и 4 заказа.",
    "Конверсия: 3 из 10, то есть 10 заявок и 4 заказа.",
], ids=[f"N{i}" for i in range(56, 64)])
def test_incompatible_periods_and_unreconciled_counts(text):
    with pytest.raises(ObservationsNeeded, match="cohort_counts"):
        calculate(text)


@pytest.mark.parametrize("text,answer", [
    ("Conversion: 4 leads out of 10 clicks.", "4/10 × 100 = 40%"),
    ("CPL: 10 лидов в неделю, 1000 ₽ в неделю.", "1000/10 = 100 ₽"),
    ("CPL: 200 USD, 12 leads in 2024, spend in 2024.", "200/12 = 16,67 USD"),
    ("Конверсия: 3 из 10, то есть 10 заявок и 3 заказа.", "3/10 × 100 = 30%"),
    ("CPL: 2025 USD, 12 leads in 2024.", "2025/12 = 168,75 USD"),
], ids=[f"N{i}" for i in range(64, 69)])
def test_same_period_or_consistent_counts(text, answer):
    (row,) = calculate(text)
    assert row[1] == answer
