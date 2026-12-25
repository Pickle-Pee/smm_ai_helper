"""Independent counterexamples through local calculation and module dispatch."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.marketing_copilot.orchestrator_adapter import _copy_requirements
from app.marketing_tools.lead_funnel import LeadFunnelCalculator
from app.marketing_tools.observed_metrics import ObservationsNeeded
from app.module_execution.executors import ExecutorOutputError
from app.module_registry import ModuleId
from app.services.url_analyzer import UrlAnalyzer
from tests.test_module_executors import FakeModel, dispatch, fact, facts_for_module, request
from tests.test_w113_finance import chat


@pytest.mark.parametrize("text", [
    "Маржинальность: валовая прибыль 150 ₽, выручка 100 ₽.",
    "Динамика валовой маржинальности с 80% до 120%.",
    "Конверсия выросла с 10% до 110%.",
    "Conversion changed from 5 USD to 8 USD.",
    "Конверсия выросла с 3 заказов до 4 заказов.",
    "Динамика выручки с 7 лидов до 9 лидов.",
    "Изменение CAC с 10% до 15%.",
    "Изменение в процентных пунктах с 5 USD до 7 USD.",
])
def test_change_preserves_the_measure_and_units(text):
    with pytest.raises(ObservationsNeeded):
        LeadFunnelCalculator().calculate_message(text)
    assert "=" not in chat(text)


@pytest.mark.parametrize("text", [
    "ROI: инвестиции 900 ₽, выручка 3000 ₽.",
    "Посчитай ROI: затраты 500 ₽, 4 заказа.",
    "Calculate return on investment: spend 400 USD.",
])
def test_no_free_generation_or_other_metric_for_unsupported_roi(text):
    for workspace in (False, True):
        assert "ROI" in chat(text, workspace=workspace)
    with pytest.raises(ObservationsNeeded, match="roi"):
        LeadFunnelCalculator().calculate_message(text)


@pytest.mark.parametrize("text,answer", [
    ("Конверсия выросла с 12,5% до 15%.", "+2,5 п.п."),
    ("Изменение ROAS с 120% до 240%.", "+100%"),
    ("Динамика CAC с 700 ₽ до 350 ₽.", "-50%"),
    ("Динамика выручки с 0 ₽ до 900 ₽.", "не определена"),
])
def test_change_controls(text, answer):
    assert answer in chat(text)


@pytest.mark.parametrize("detail", [
    "Бюджет на продвижение за 750 ₽.", "Купили рекламу за 750 ₽.",
    "Ad spend for 750 USD.", "Стоимость привлечения 750 ₽.",
])
def test_ad_spend_is_not_the_offer_price(detail):
    requirement, = _copy_requirements("Напиши два объявления. " + detail)
    assert "price" not in requirement.value


@pytest.mark.parametrize("body", [
    "Цена: 250 ₽\nЗапись открыта.",
    "Успейте записаться\nСтоимость: 250 ₽\nПишите нам.",
    "Цена: 250 ₽.",
])
def test_explicit_price_label_on_its_own_line(body):
    facts = (*facts_for_module(ModuleId.CREATOR), fact("creator_copy_format", {"price": "250.00 ₽"}))
    model = FakeModel(lambda raw, _: raw["post"].update(body=body))
    result = dispatch(request(ModuleId.CREATOR, facts=facts), model)
    assert result.payload["post"]["body"] == body
    assert len(model.calls) == 1


@pytest.mark.parametrize("module", [ModuleId.CREATOR, ModuleId.COMPETITOR_ANALYSIS, ModuleId.POSITIONING])
@pytest.mark.parametrize("field", ["assumptions", "limitations"])
def test_uncited_notes_cannot_carry_invented_results(module, field):
    model = FakeModel(lambda raw, _: raw[field].append("Продажи выросли на 295%."))
    with pytest.raises(ExecutorOutputError):
        dispatch(request(module), model)
    assert len(model.calls) == 1


@pytest.mark.parametrize("complete", [False, True])
def test_competitor_quote_cannot_lose_qualifier_at_excerpt_limit(monkeypatch, complete):
    # 10 * (496 + newline) leaves exactly 30 characters in the page excerpt.
    claim = "Скидка 35% на весь ассортимент"
    assert len(claim) == 30
    lines = ["A" * 496] * 10 + [claim + ("" if complete else " только при самовывозе.")]
    response = SimpleNamespace(status_code=200, url="https://competitor.example/page",
                               headers={"content-type": "text/html"},
                               text="<body>" + "".join(f"<p>{line}</p>" for line in lines) + "</body>")
    fetch = AsyncMock(return_value=response)
    monkeypatch.setattr("app.services.url_analyzer.fetch_public", fetch)
    model = FakeModel(lambda raw, _: raw["outputs"][0].update(text=claim, kind="OBSERVATION"))
    req = request(ModuleId.COMPETITOR_ANALYSIS, outputs=("offers",))
    if complete:
        dispatch(req, model, UrlAnalyzer())
    else:
        with pytest.raises(ExecutorOutputError):
            dispatch(req, model, UrlAnalyzer())
    fetch.assert_awaited_once()
    assert len(model.calls) == 1


@pytest.mark.parametrize("module", [ModuleId.MARKET_ANALYSIS, ModuleId.VIRTUAL_CMO, ModuleId.EXPERIMENTS])
@pytest.mark.parametrize("field", ["assumptions", "limitations"])
def test_strategy_notes_cannot_carry_invented_results(module, field):
    from tests.test_strategy_intelligence import run, valid_request

    with pytest.raises(ExecutorOutputError):
        run(valid_request(module), lambda raw, _: raw[field].append("Продажи выросли на 295%."))


@pytest.mark.parametrize("body,accepted", [
    ("1. Изучите предложение.\n2. Сравните условия.", True),
    ("1. Проверьте стоимость\n2. Обсудите заказ\n3. Запишитесь", True),
    ("1. Изучите предложение.\n3. Сравните условия.", False),
    ("1. Скидка 20%.\n2. Запишитесь.", False),
    ("1. 5 продаж.\n2. Получите подарок.", False),
    ("1.5% дохода.\n2. Обсудите детали.", False),
])
def test_creator_sequential_list_is_not_a_business_quantity(body, accepted):
    model = FakeModel(lambda raw, _: raw["post"].update(body=body, cta="Обсудим B2B-проект"))
    req = request(ModuleId.CREATOR)
    if accepted:
        assert dispatch(req, model).payload["post"]["body"] == body
    else:
        with pytest.raises(ExecutorOutputError):
            dispatch(req, model)
    assert len(model.calls) == 1


@pytest.mark.parametrize("detail,price", [
    ("Два рекламных текста для курса за 2750 ₽.", "2750.00 ₽"),
    ("Напиши два объявления. Бюджет на рекламное размещение, стоимость: 15 000 ₽.", None),
    ("Напиши два объявления. Бюджет 5000 ₽, цена 300 ₽.", "300.00 ₽"),
])
def test_spend_context_does_not_consume_a_product_price(detail, price):
    requirement, = _copy_requirements(detail)
    assert requirement.value.get("price") == price


@pytest.mark.parametrize("tail", ["в день", "за час", "при предоплате", "per day", "99 мест"])
def test_wrapped_price_cannot_add_billing_terms(tail):
    facts = (*facts_for_module(ModuleId.CREATOR), fact("creator_copy_format", {"price": "250.00 ₽"}))
    model = FakeModel(lambda raw, _: raw["post"].update(body="Цена: 250 ₽\n" + tail))
    with pytest.raises(ExecutorOutputError):
        dispatch(request(ModuleId.CREATOR, facts=facts), model)


@pytest.mark.parametrize("source,fragment", [
    ("Не более\n10 продаж", "10 продаж"),
    ("Срок 10 дней\nпосле оплаты", "Срок 10 дней"),
])
def test_line_wrap_is_not_an_assertion_boundary(source, fragment):
    from app.module_execution.executors.intelligence_common import require_supported_numbers

    with pytest.raises(ExecutorOutputError):
        require_supported_numbers(fragment, (source,))
