"""Arithmetic from literal user facts. The model and QC agree on a fabricated answer."""
import asyncio
from decimal import Inexact, localcontext
from unittest.mock import AsyncMock, patch

import pytest

from app.marketing_tools.lead_funnel import LeadFunnelCalculator
from app.marketing_tools.observed_metrics import ObservationsNeeded
from app.services.chat_response_service import ChatResponseService
from tests.test_copilot_observed_metrics import calculate

# Wave 11.2 Metric-Probe N45–51. The original probes accepted 98765 in chat.
PROBES = [
    ("Рассчитай CAC. Расход на привлечение 12000 ₽, 20 новых клиентов.", "600 ₽"),
    ("Рассчитай ROAS. Расход на рекламу 12000 ₽, атрибутированная выручка 36000 ₽.", "3x"),
    ("Какой ROMI, если расходы на маркетинг 12000 ₽, инкрементальная валовая прибыль до затрат на маркетинг 18000 ₽?", "50%"),
    ("Какой средний чек? Выручка 30000 ₽, 20 заказов.", "1500 ₽"),
    ("Какая маржинальность? Выручка 30000 ₽, прямые затраты 18000 ₽.", "40%"),
    ("Посчитай выручку. Продано 6 штук по 1200 ₽.", "7200 ₽"),
    ("Как изменилась выручка? В ноябре 10000 ₽, в декабре 11500 ₽.", "+15%"),
]
VALID = PROBES + [
    ("CAC: 12000 ₽ затрат на привлечение, 20 новых клиентов.", "600 ₽"),
    ("ROAS: 12000 ₽ рекламных расходов, 36000 ₽ атрибутированной выручки.", "3x"),
    ("ROMI: 12000 ₽ маркетинговых расходов, 18000 ₽ инкрементальной валовой прибыли до расходов на маркетинг.", "50%"),
    ("Средний чек: 30000 ₽ выручки, 20 заказов.", "1500 ₽"),
    ("Валовая прибыль и маржинальность: 30000 ₽ выручки, 18000 ₽ себестоимости.", "12000 ₽"),
    ("Валовая прибыль и маржинальность: 30000 ₽ выручки, 18000 ₽ себестоимости.", "40%"),
    ("Конверсия: 4 оплаты из 12 диалогов.", "33,33%"),
    ("Конверсия выросла с 10% до 15%.", "+5 п.п."),
    ("Конверсия выросла с 10% до 15%.", "+50%"),
    ("Конверсия: 0 продаж из 100 заявок.", "= 0%"),
    ("CPA: расходы 1200 ₽, 3 целевых действия.", "400 ₽"),
    ("CPL: 5 заявок при расходах 5000 ₽.", "1000 ₽"),
    ("Стоимость записи: 6 записей, потратили 240 EUR.", "40 EUR"),
    ("Стоимость визита: 4 визита, потратили 240 EUR.", "60 EUR"),
    ("Валовая прибыль: выручка 900 ₽, себестоимость 1000 ₽.", "-100 ₽"),
    ("ROMI: маркетинговые расходы 1000 ₽, инкрементальная валовая прибыль до расходов на маркетинг 300 ₽.", "-70%"),
    ("Динамика выручки с 1000 ₽ до 750 ₽.", "-25%"),
    ("Изменение с 800 заказов до 700 заказов.", "-100 заказ"),
    ("CAC: acquisition costs £1,200.50, 5 new customers.", "240,1 GBP"),
    ("ROAS: ad spend 200 USD, attributed revenue 100 USD.", "0,5x"),
    ("Gross margin: revenue 200 EUR, COGS 240 EUR.", "-20%"),
    ("ROMI: marketing costs $200, incremental gross profit before marketing costs $300.", "50%"),
    ("Average order value: revenue 12 000,50 EUR, 2 orders.", "6000,25 EUR"),
    ("AOV: выручка 30\u202f000,10 ₽, 20 orders.", "1500,01 ₽"),
    ("Revenue: sold 6 units at $4.99.", "29,94 USD"),
    ("CPA: spend 500 USD, 10 target actions.", "50 USD"),
    ("Валовая маржинальность: валовая прибыль 500 ₽, выручка 2000 ₽.", "25%"),
    ("Conversion changed from 0% to 10%.", "+10 п.п."),
    ("Cost per visit: spend 400 USD, 20 visits.", "20 USD"),
    ("Cost per booking: spend 400 USD, 10 bookings.", "40 USD"),
    ("CAC: расходы на привлечение 200 USD, 2 новых клиента. Объясните расчёт.", "100 USD"),
]
INVALID = [
    "CPL: 0 заявок при расходах 5000 ₽.",
    "CAC: рекламные расходы 12000 ₽, 20 новых клиентов.",
    "CAC: расходы на привлечение 12000 ₽, 20 заказов.",
    "CAC: 0 новых клиентов при затратах на привлечение 12000 ₽.",
    "ROAS: расходы на рекламу 200 USD, выручка 300 USD.",
    "ROAS: расходы на рекламу 200 USD, атрибутированная выручка 300 EUR.",
    "ROMI: расходы на маркетинг 1000 ₽, прибыль 2500 ₽.",
    "ROMI: расходы на маркетинг 1000 ₽, выручка 2500 ₽.",
    "ROMI: расходы на маркетинг 1000 ₽, инкрементальная валовая прибыль 2500 ₽.",
    "Маржинальность: оборот 30000 ₽, выручка 18000 ₽.",
    "Валовая маржинальность: выручка 0 ₽, себестоимость 500 ₽.",
    "Средний чек: выручка 2000 ₽, 12 заказов, 2 возврата.",
    "Средний чек: выручка 2000 ₽ в июле, в мае 12 заказов.",
    "CAC: воронка А — затраты на привлечение 500 ₽, воронка Б — 2 новых клиента.",
    "CAC: расходы на привлечение 2000 ₽ из ВК, 4 новых клиента из Telegram.",
    "Средний чек: магазин А — выручка 1000 ₽, магазин Б — 3 заказа.",
    "Средний чек: выручка 1000 ₽, 2 заказа и 3 заказа.",
    "Средний чек: выручка 1000 ₽, 0 заказов.",
    "Средний чек: выручка 1000 ₽, 2,5 заказа.",
    "Средний чек: выручка 1000 ₽, 2 тысячи заказов.",
    "CPA: 150 EUR, 5 кликов.",
    "ROAS: расходы на рекламу 0 ₽, атрибутированная выручка 300 ₽.",
    "CAC: acquisition costs $1,200, 8 new customers.",
    "CAC: acquisition costs 500-600 USD, 8 new customers.",
    "CAC: acquisition costs USD 500, about 8 new customers.",
    "Average order value: revenue GBP 300 this week, 9 orders last week.",
    "Conversion change: 10% or 15%.",
    "CAC? Рекламные затраты на привлечение 12000 ₽, 20 новых клиентов.",
    "Динамика: выручка в мае 5000 ₽, расходы в июне 4000 ₽.",
    "Выручка была в ноябре 100 ₽, в декабре затраты 200 ₽, как изменилась выручка?",
    "Динамика выручки в декабре 100 ₽, в ноябре 80 ₽.",
    "Средний чек: выручка 3000 ₽ вчера, 3 заказа сегодня.",
    "CAC: расходы на привлечение 1200 ₽ в июле, 6 новых клиентов за неделю.",
    "CAC: затраты на привлечение 3000 ₽, 3 новых клиента и пять новых клиентов.",
]


def chat(text, history=(), *, workspace=True):
    model = AsyncMock(return_value={"reply": "Итог 98765."})
    qc = AsyncMock(return_value=('{"reply":"Итог 98765."}', {}))
    with patch("app.services.chat_response_service.generate_assistant_reply", model), \
            patch("app.services.qc_shortener.openai_chat", qc):
        reply = asyncio.run(ChatResponseService().generate(text, "", {}, list(history), workspace_dialogue=workspace))
    model.assert_not_awaited()
    qc.assert_not_awaited()
    assert "98765" not in reply["reply"]
    return reply["reply"]


@pytest.mark.parametrize("text,answer", VALID)
def test_direct_and_chat_agree_without_free_generation(text, answer):
    assert answer in calculate(text)
    assert answer in chat(text)
    assert answer in chat(text, workspace=False)


@pytest.mark.parametrize("text", INVALID)
def test_missing_or_ambiguous_basis(text):
    with pytest.raises(ObservationsNeeded):
        LeadFunnelCalculator().calculate_message(text)
    assert chat(text)


def test_user_only_recomputation_without_assistant_amounts():
    prior = [{"role": "user", "text": "Валовая прибыль: выручка 30000 ₽, себестоимость 18000 ₽."},
             {"role": "assistant", "text": "Итог 98765."}]
    assert "40%" in chat("А маржинальность?", prior)
    assert "40%" not in chat("А маржинальность?", prior[1:])
    assert "40%" not in chat("А маржинальность в мае?", prior)
    assert "50%" in chat("Поправка: себестоимость 15000 ₽. Какая маржинальность?", prior)
    assert "40%" not in chat("Поправка: себестоимость 15000 USD. Какая маржинальность?", prior)


def test_rounding_independent_of_caller():
    with localcontext() as ctx:
        ctx.prec = 3
        ctx.traps[Inexact] = True
        assert "333,33 ₽" in chat("Средний чек: выручка 1000 ₽, 3 заказа.")


def test_direct_followup_uses_only_scoped_user_input():
    from app.marketing_copilot.contracts import IntentKind
    from app.marketing_copilot.presentation import calculation_presentation
    from tests.test_copilot_application import run, service
    result = run(service(IntentKind.LEAD_FUNNEL_CALCULATION), "А маржинальность?", has_prior_chat=True,
                 previous_calculation_input="Валовая прибыль: выручка 30000 ₽, прямые затраты 18000 ₽.")
    dto = calculation_presentation(result.direct_result)
    assert "40%" in dto.outputs["Валовая маржинальность"]
    assert "приняты за себестоимость" in dto.row_order[0]
    assert "валовая прибыль / выручка" in dto.formula


@pytest.mark.parametrize("text", ["Что такое CAC?", "Напиши пост о конверсии 20%.",
                                  "Какие изменения в бизнесе?", "Как обеспечить рост?", "Зачем измерять конверсию?",
                                  "Рассчитай лиды при бюджете 10000 и CPL 500"])
def test_unrelated_route_not_intercepted(text):
    from app.marketing_tools.financial_metrics import asks_for_observations
    assert not asks_for_observations(text)


@pytest.mark.parametrize("text", [
    "Средний чек: выручка 30000 ₽ за первую неделю, 20 заказов за вторую неделю.",
    "Средний чек: выручка 30000 ₽ в понедельник, 20 заказов во вторник.",
    "Средний чек: выручка 30000 ₽ в Москве, 20 заказов в Казани.",
    "CAC: расходы на привлечение 12000 ₽ в Facebook, 20 новых клиентов из Google.",
    "CAC: затраты на привлечение 1000 ₽ и до 20 новых клиентов.",
    "ROAS: расходы на рекламу 12000 ₽, до 36000 ₽ атрибутированной выручки.",
    "CAC: acquisition costs 500 USD, up to 5 new customers.",
    "Динамика выручки в мае до 1000 ₽, в июне 500 ₽.",
    "Динамика выручки в мае 1000 ₽ в Москве, в июне 1500 ₽ в Казани.",
])
def test_unbound_qualifiers_never_become_exact_facts(text):
    with pytest.raises(ObservationsNeeded):
        LeadFunnelCalculator().calculate_message(text)
    assert chat(text)


@pytest.mark.parametrize("text,answer", [
    ("12000 ₽ затрат на привлечение, 20 новых клиентов.", "600 ₽"),
    ("12000 ₽ рекламных расходов, 36000 ₽ атрибутированной выручки.", "3x"),
    ("12000 ₽ маркетинговых расходов, 18000 ₽ инкрементальной валовой прибыли до расходов на маркетинг.", "50%"),
    ("30000 ₽ выручки, 20 заказов.", "1500 ₽"),
    ("30000 ₽ выручки, 18000 ₽ себестоимости.", "40%"),
    ("4 оплаты из 12 диалогов.", "33,33%"),
    ("0 продаж из 100 заявок.", "= 0%"),
])
def test_standalone_observations(text, answer):
    assert answer in calculate(text)
    assert answer in chat(text)


def test_standalone_zero_base():
    text = "0 заявок при расходах 5000 ₽."
    with pytest.raises(ObservationsNeeded, match="positive_denominator"):
        LeadFunnelCalculator().calculate_message(text)
    assert "не определён" in chat(text)
