"""Wave 11.4. Exercise the public parser and its two delivery surfaces."""
from decimal import Inexact, localcontext
from fractions import Fraction

import pytest

from app.marketing_tools.lead_funnel import LeadFunnelCalculator
from app.marketing_tools.observed_metrics import ObservationsNeeded
from tests.test_copilot_observed_metrics import calculate
from tests.test_w113_finance import chat


VALID = [
    ("CPL: Расход 3000 ₽ за 5 дней. 10 лидов ежедневно.", "3000/50 = 60 ₽"),
    ("CPL: 3000 ₽ в день за 5 дней. Всего 10 лидов.", "15000/10 = 1500 ₽"),
    ("CPL: 700 ₽ за семь рабочих дней, 2 лида в рабочий день.", "700/14 = 50 ₽"),
    ("Посчитай CPL. Общий расход 3000 ₽ за 5 дней, 10 лидов в день.", "3000/50 = 60 ₽"),
    ("Посчитай CPL. Расход 3000 ₽ в день за 5 дней, всего 10 лидов.", "15000/10 = 1500 ₽"),
    ("CPL: общий расход 3000 ₽, 10 лидов ежедневно в течение недели.", "3000/70 = 42,86 ₽"),
    ("CPL: общий расход 14000 ₽ за неделю, 20 лидов ежедневно.", "14000/140 = 100 ₽"),
    ("CPL: расход 2000 ₽ ежедневно в течение недели, 140 лидов всего.", "14000/140 = 100 ₽"),
    ("CPL: расход 2000 ₽ в день, 20 лидов в день за одинаковый период.", "2000/20 = 100 ₽"),
    ("CPL: 10 лидов в среднем за день, общий расход 3000 ₽ за пять дней.", "3000/50 = 60 ₽"),
    ("CPL: расход 3000 ₽ за 3 рабочих дня, 10 лидов в рабочий день.", "3000/30 = 100 ₽"),
    ("CPL: total spend $140 over a week, 2 leads per day.", "140/14 = 10 $"),
    ("Стоимость записи: за 2 недели потрачено 2800 ₽, 5 записей ежедневно.", "2800/70 = 40 ₽"),
    ("Cost per visit: 3 visits daily, spend 280 EUR over 7 days.", "280/21 = 13,33 EUR"),
    ("Конверсия: 10 лидов в день, 25 продаж за 5 дней.", "25/50 × 100 = 50%"),
    ("Средний чек: 120000 ₽ выручки за три месяца, 20 заказов ежемесячно.", "120000/60 = 2000 ₽"),
    ("AOV: revenue 3600 USD over three months, 12 orders monthly.", "3600/36 = 100 USD"),
    ("CAC: расходы на привлечение 500 ₽ в день за 4 дня, всего 10 новых клиентов.", "2000/10 = 200 ₽"),
    ("CPA: расходы 350 ₽ за неделю, 5 целевых действий в день.", "350/35 = 10 ₽"),
    ("ROAS: ad spend 200 EUR per day, attributed revenue 600 EUR daily.", "600/200 = 3x"),
    ("ROMI: marketing costs $40 over 2 days, incremental gross profit before marketing costs $10 daily.", "-50%"),
    ("Валовая прибыль: выручка 300 ₽ за 4 дня, себестоимость 100 ₽ в день.", "300 − 400 = -100 ₽"),
    ("Конверсия выросла с 0% до 5%.", "+5 п.п."),
    ("Конверсия выросла с 0% до 5%.", "не определена"),
    ("Конверсия снизилась с 20% до 15%.", "-5 п.п."),
    ("Конверсия снизилась с 20% до 15%.", "-25%"),
    ("Посчитай выручку. Продано 3 штуки по 0,0150 ₽.", "0,05 ₽"),
]
UNSAFE = [
    "Конверсия: 100 лидов в Москве, 2 продажи в Казани.",
    "Конверсия: 100 лидов за неделю, 2 продажи по будням.",
    "Конверсия: 100 лидов, 2 продажи с каждого канала.",
    "CPL: 3000 ₽, 10 лидов в Казани, 2 из 5.",
    "CPL: расходы 10000 ₽ в Москве, 100 лидов в Казани.",
    "CPL: 3000 ₽, будет 10 лидов.",
    "CPL: 3000 ₽, 10 лидов, ещё пять лидов.",
    "ROAS: ad spend 300 USD over a week, attributed revenue 1000 USD this month.",
    "AOV: revenue 1000 EUR over 3 months, 10 orders last week.",
    "CPL. Channel A: 100 USD a day, 10 leads a day. Channel B: 100 USD, 20 leads.",
    "CPL. Канал A: 3000 ₽, 10 лидов. Канал a: 100 ₽, 2 лида.",
    *(f"CPL: расход 3000 ₽ за неделю, 10 лидов {suffix}." for suffix in (
        "с каждого канала", "на проект", "по будням", "через день", "каждые два дня",
        "в час", "за смену", "/сут.")),
    "Посчитай CPL. Расход 3000 ₽, 10 лидов ежедневно в течение недели.",
    "CPL: 3000 ₽, 10 лидов в день.",
    "CPL: расход 3000 ₽ за 5 дней, 10 лидов за 6 дней.",
    "CPL: расход 3000 ₽ в день, всего 10 лидов.",
    "CPL: расход 12000 ₽ за январь, 20 лидов за февраль.",
    "CAC: расход 12000 ₽ за январь, 20 клиентов за февраль.",
    "CPL: 3000 ₽ за неделю, 10 лидов в рабочий день.",
    "CPL: 3000 ₽ за пять рабочих дней, 10 лидов ежедневно.",
    "CPL: 3000 ₽ за месяц, 10 лидов в день.",
    "CPL: 3000 ₽ за год, 10 лидов в день.",
    "CPL: 3000 ₽ за одну заявку, 10 заявок.",
    "CPL: 3000 ₽ всего, 10 лидов на каждый канал.",
    "CPL: 3000 ₽ всего, 10 лидов на каждый филиал.",
    "CPL: 3000 ₽ всего, 10 лидов из одного источника.",
    "CPL: расход проекта А 3000 ₽, 10 лидов проекта Б.",
    "CPL: в когорте А расход 3000 ₽, в когорте Б 10 лидов.",
    "CPL: 3000 ₽ в Telegram, 10 лидов из ВК.",
    "CPL: 3000 ₽, ожидаем 10 лидов.",
    "CPL: 3000 ₽, 10 лидов ежеднвно.",
    "CPL: 3000 ₽ за 5 дней, 10 лидов в день, всего 70 лидов.",
    "CPL: 3000 ₽ и 10 EUR, 10 лидов.",
    "CPL. Канал A: 3000 ₽, 10 лидов. Канал B: 100 EUR, 2 лида.",
    "CPL: 3000 ₽, 10 лидов, из них 5 лидов с рекламы.",
    "ROAS: расход 15000 ₽ в месяц, выручка 3000 ₽ в день.",
    "ROAS: рекламный расход 0 ₽, атрибутированная выручка 50000 ₽.",
    "Средний чек: 50 продаж за месяц, из них пять возвратов.",
    "Средний чек: выручка 10000 ₽, 20 заказов, 2 частичных возврата.",
    "Средний чек: выручка 10000 ₽ до скидок, 20 заказов.",
    "CAC: расходы на привлечение 5000 ₽ без зарплат, 20 новых клиентов.",
    "Conversion: 12 leads daily, 5 sales.",
    "Конверсия: 3 продажи из 12 лидов ежедневно.",
    "CPL: расход 3000 ₽ в неделю за 5 дней, всего 20 лидов.",
]


@pytest.mark.parametrize("text,answer", VALID)
def test_aligned(text, answer):
    assert answer in calculate(text)
    assert answer in chat(text)
    assert answer in chat(text, workspace=False)


@pytest.mark.parametrize("text", UNSAFE)
def test_incompatible(text):
    with pytest.raises(ObservationsNeeded):
        LeadFunnelCalculator().calculate_message(text)
    assert "=" not in chat(text)


def test_weighted_channels():
    text = "Посчитай CPL. Два рекламных канала. Канал A: 10000 ₽, 100 лидов. Канал B: 20000 ₽, 50 лидов."
    assert calculate(text).splitlines() == [
        "Канал A · CPL: 10000/100 = 100 ₽", "Канал B · CPL: 20000/50 = 400 ₽", "Общий CPL: 30000/150 = 200 ₽"]


def test_do_not_import_old_or_rebased_facts():
    history = [{"role": "user", "text": "Средний чек: 120000 ₽ выручки за три месяца, 20 заказов ежемесячно."},
               {"role": "assistant", "text": "2000 ₽"}]
    correction = "Поправка: 30 заказов. Средний чек?"
    assert "=" not in chat(correction, history)
    assert "=" not in chat(correction, history + [{"role": "user", "text": "Другое дело"},
                                                 {"role": "assistant", "text": "20 заказов"}] * 30)


@pytest.mark.parametrize("amount,leads", [("0", 3), ("0.01", 2), ("0.00000001", 7), ("586.23", 13),
                                          ("100", 3), ("12345678901234.56", 11)])
@pytest.mark.parametrize("a,b", [(1, 1), (2, 1), (1, 2), (2, 2)])
def test_cpl_invariants(amount, leads, a, b):
    # Independent rational oracle. Round once, half up, even for sub-cent spends.
    spend = Fraction(amount) * a
    count = leads * b
    cents = int(spend * 100 / count + Fraction(1, 2))
    expected = f"{cents // 100},{cents % 100:02d}".rstrip("0").rstrip(",")
    whole, part = divmod(int(spend * 10**8), 10**8)
    literal = f"{whole}.{part:08d}"
    total, remainder = divmod(int(spend * 7 * 10**8), 10**8)
    for text in (f"CPL: расход {literal} ₽, {count} лидов.",
                 f"CPL: {count} лидов, расход {literal} ₽.",
                 f"CPL: {count} лидов в день, расход {literal} ₽ в день.",
                 f"CPL: расход {total}.{remainder:08d} ₽ за неделю, {7 * count} лидов всего.",
                 f"CPL: расход {literal} ₽ ежедневно за неделю, всего {7 * count} лидов.",
                 f"CPL: расход {literal} ₽, {count} лидов. Офис 47.",
                 f"CPL: расход {literal} ₽ за 2 дня, всего {count} лидов."):
        with localcontext() as ctx:
            ctx.prec = 3
            ctx.traps[Inexact] = True
            rows = LeadFunnelCalculator().calculate_message(text).rows
        assert rows[0][1].endswith(f"= {expected} ₽")
