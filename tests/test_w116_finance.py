"""Observed metrics must share a complete factual basis before arithmetic."""
import pytest

from app.marketing_tools.financial_metrics import asks_for_observations
from app.marketing_tools.lead_funnel import LeadFunnelCalculator
from app.marketing_tools.observed_metrics import ObservationsNeeded
from tests.test_copilot_observed_metrics import calculate
from tests.test_w113_finance import chat


UNSAFE = {
    "missing-days": "Конверсия: 100 заявок и 10 продаж. В расчёт не вошли три дня.",
    "mixed-plan-suffix": "Конверсия: 100 заявок, 10 продаж по плану.",
    "mixed-plan-ratio": "Конверсия: 3 продажи из 12 заявок по плану.",
    "mixed-unlabeled": "Конверсия: 80 заявок, план 8 продаж.",
    "cohort-fronted": "Конверсия: от новых клиентов 100 заявок, 10 продаж постоянным.",
    "cohort-fronted-city": "Конверсия: В москве 80 заявок, 8 продаж в казани.",
    "missing-weekend": "Конверсия: 100 заявок, 10 продаж. За выходные сведений нет.",
    "mixed-future": "Conversion: actual 50 leads, forecast 10 sales.",
    "mixed-goal": "Конверсия: факт 40 лидов, цель 15 продаж.",
    "separate-exclusion": "Конверсия: 30 заявок и 3 продажи. Кроме выходных.",
    "separate-missing": "Конверсия: 4 продажи из 12 заявок. Данные не полные.",
    "period-relative": "Конверсия: 80 лидов в марте, 8 продаж в прошлом месяце.",
    "period-range": "CPL: за 1–7 марта 900 ₽, за март 30 лидов.",
    "period-conflict": "Конверсия: 80 лидов за 7 дней, 12 продаж за 8 дней.",
    "period-changed": "Средний чек: выручка 3000 ₽ за январь, 10 заказов за прошлый месяц.",
    "work-calendar": "Конверсия: 40 лидов за 5 рабочих дней, 2 продажи в календарный день.",
    "calendar-work": "CPL: 800 ₽ за 7 календарных дней, 2 лида в рабочий день.",
    "work-rate": "Средний чек: выручка 3000 ₽ в рабочий день, 5 заказов в день.",
    "cohort-split": "Конверсия: 100 заявок от новых клиентов, 10 продаж постоянным.",
    "cohort-lowercase": "Конверсия: 80 заявок в москве, 8 продаж в казани.",
    "cohort-named": "Конверсия: 90 заявок когорты А, 6 продаж когорты Б.",
    "daily-exception": "Конверсия: 150 лидов за неделю, 3 продажи ежедневно кроме праздников.",
    "daily-missing": "Конверсия: 150 лидов за неделю, 3 продажи ежедневно, один день данных нет.",
    "daily-corrected": "Конверсия: 150 лидов за неделю, 3 продажи ежедневно, кроме одного дня с нулём.",
    "daily-attributed": "За неделю получено 150 заявок. Из них ежедневно по 3 оплаты кроме выходных. Посчитай конверсию.",
    "mixed-stages": "Конверсия: факт 60 лидов, план 6 продаж.",
    "mixed-explicit": "Конверсия: план 8 продаж из 40 лидов по факту.",
    "mixed-cost": "CPL: факт 3000 ₽, план 10 лидов.",
    "mixed-english": "Conversion: 40 actual leads, 5 planned sales.",
    "mixed-price": "Средний чек: выручка 2000 ₽, план 10 заказов.",
    "missing-last": "Итоговая конверсия: 60 посетителей, 12 заявок, продажи неизвестны.",
    "missing-middle": "Конверсия по этапам: 60 лидов, записи неизвестны, 3 продажи.",
    "missing-denominator": "Конверсия в покупку: 9 покупок, заявок нет в отчёте.",
    "missing-ratio": "Конверсия: 9 продаж из 30 лидов, данные неполные.",
    "funnel-split": "Конверсия: воронка А — 80 лидов, воронка Б — 8 продаж.",
    "funnel-merged": "Общая конверсия. Воронка А: 80 лидов, 20 заявок. Воронка Б: 12 визитов, 6 продаж.",
    "funnel-ratio": "Конверсия: воронка А — 3 продажи из 12 лидов, воронка Б — 3 визита.",
    "funnel-incomplete": "CPL. Воронка А: 900 ₽, 30 лидов. Воронка Б: 400 ₽, 8 лидов. Воронка В: нет данных.",
    "funnel-plan": "CPL. Воронка А: 900 ₽, 30 лидов. План: 400 ₽, 8 лидов.",
}

VALID = [
    ("Конверсия в продажу: в Москве 100 заявок и 10 продаж.", "10/100 × 100 = 10%"),
    ("Вместо плана посчитай конверсию: 100 заявок, 10 продаж.", "10/100 × 100 = 10%"),
    ("В Туле 100 заявок и 10 продаж. Конверсия? Ответ в таблице.", "10/100 × 100 = 10%"),
    ("Конверсия за месяц: 100 заявок, из которых 10 продаж.", "10/100 × 100 = 10%"),
    ("Конверсия: 100 заявок, из них только 10 продаж.", "10/100 × 100 = 10%"),
    ("Конверсия: 100 лидов -> 20 заявок -> 10 продаж. По этапам.", "10/20 × 100 = 50%"),
    ("Конверсия: 100 лидов, по факту 5 продаж.", "5/100 × 100 = 5%"),
    ("Конверсия: 80 лидов в марте, 8 продаж в марте.", "8/80 × 100 = 10%"),
    ("CPL: за 1–7 марта 900 ₽, за 1–7 марта 30 лидов.", "900/30 = 30 ₽"),
    ("Конверсия: 40 лидов за 5 рабочих дней, 2 продажи в рабочий день.", "10/40 × 100 = 25%"),
    ("CPL: 840 ₽ за 7 календарных дней, 2 лида в календарный день.", "840/14 = 60 ₽"),
    ("Средний чек: выручка 3000 ₽ в рабочий день, 5 заказов в рабочий день.", "3000/5 = 600 ₽"),
    ("Конверсия: факт 60 лидов, 6 продаж.", "6/60 × 100 = 10%"),
    ("Конверсия: 150 лидов за неделю, 3 продажи ежедневно.", "21/150 × 100 = 14%"),
    ("Конверсия по этапам: 60 лидов, 12 записей, 3 продажи.", "3/12 × 100 = 25%"),
    ("Конверсия: 9 продаж из 30 лидов.", "9/30 × 100 = 30%"),
]


@pytest.mark.parametrize("text", UNSAFE.values(), ids=UNSAFE)
def test_require_same_observed_basis(text):
    with pytest.raises(ObservationsNeeded):
        LeadFunnelCalculator().calculate_message(text)
    assert "=" not in chat(text)
    assert "=" not in chat(text, workspace=False)


@pytest.mark.parametrize("text,answer", VALID, ids=[f"V{i}" for i in range(len(VALID))])
def test_same_observed_basis(text, answer):
    assert answer in calculate(text)
    assert answer in chat(text)
    assert answer in chat(text, workspace=False)


def test_labeled_funnels_are_independent():
    text = "CPL. Воронка А: 900 ₽, 30 лидов. Воронка Б: 400 ₽, 8 лидов."
    assert calculate(text).splitlines() == [
        "Воронка А · CPL: 900/30 = 30 ₽", "Воронка Б · CPL: 400/8 = 50 ₽"]


@pytest.mark.parametrize("text", [
    "Составь план на 7 дней с целью поднять конверсию.",
    "Напиши пост про план 20 продаж и факт 5 продаж, конверсия 25%.",
    "Forecast conversion for 100 leads.",
    "Forecast 10 leads at conversion 5%.",
    "Составь план 10 лидов с целевым CPL 100 ₽.",
])
def test_planning_and_content_stay_on_the_conversation_path(text):
    assert not asks_for_observations(text)


@pytest.mark.parametrize("context,complete", [
    ("Про конкурентов данных нет.", True),
    ("Нет сведений о поставщиках.", True),
    ("О рынке данных нет.", True),
    ("Про заявки данных нет.", False),
    ("Про конкурентов и наши продажи данных нет.", False),
    ("Данных нет за выходные.", False),
    ("Нет сведений.", False),
])
def test_separate_context_vs_incomplete_funnel(context, complete):
    from app.marketing_tools.observed_metrics import observed_metrics

    text = f"Данные владельца за ноябрь — 25 заявок, 5 заказов. {context} Нужна конверсия."
    if complete:
        assert observed_metrics(text).rows[0][1] == "5/25 × 100 = 20%"
    else:
        with pytest.raises(ObservationsNeeded):
            observed_metrics(text)
