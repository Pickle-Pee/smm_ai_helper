"""Grounded strategy budgets and the existing, narrower scheduling contract."""
from decimal import Decimal

import pytest

from app.marketing_copilot.contracts import IntentKind
from app.marketing_copilot.execution_policy import ExecutionPolicy
from app.marketing_copilot.orchestrator_adapter import OrchestratorAdapter
from app.marketing_copilot.strategy_evidence import ResourceQuote, StrategyDeliverable, StrategyEvidence
from app.marketing_orchestrator import PlanningContext
from app.marketing_tools.observed_metrics import ObservationsNeeded, observed_metrics
from app.marketing_tools.strategy_resources import StrategyScheduleTerms
from tests.test_marketing_copilot import intent


CURRENCIES = [
    ("RUB", "₽", "₽"), ("USD", "$", "USD"), ("EUR", "€", "EUR"),
    ("GBP", "£", "GBP"), ("KZT", "₸", "KZT"), ("BYN", "Br", "BYN"), ("AED", "د.إ", "AED"),
]
FORMS = [
    "{code} 1234.50", "1 234,50 {code}", "1\u00a0234.50{code}", "{code}1\u202f234,50",
    "{symbol}1,234.50", "1.234,50 {symbol}", "{symbol} 1234,50", "1’234.50{symbol}",
]


def _resolve(message, *quantities, history=None):
    evidence = StrategyEvidence(budget=tuple(ResourceQuote(source=message, quantity=q) for q in quantities))
    return evidence.grounded(message).resolve(message, history)


@pytest.mark.parametrize("code,symbol,canonical", CURRENCIES)
@pytest.mark.parametrize("form", FORMS)
def test_currency_across_resource_and_schedule_boundaries(code, symbol, canonical, form):
    quantity = form.format(code=code, symbol=symbol)
    text = f"Бюджет {quantity}. Лимит выпуска 11 изделий в неделю."
    result = _resolve(text, quantity)
    assert not result.questions
    assert result.resources.budget == (Decimal("1234.50"), canonical)
    report = " ".join(result.report(None))
    assert f"1234.5 {canonical}" in report and "11 изделий в неделю" in report
    terms = result.schedule(None, ("channel_pilot", "budget_allocation"))
    if code in {"RUB", "USD", "EUR"}:
        assert terms == StrategyScheduleTerms("617.25", canonical)
        assert "недоступно" not in report
    else:
        assert terms == StrategyScheduleTerms()
        assert f"распределение бюджета в {canonical} недоступно" in report
        with pytest.raises(ValueError):
            StrategyScheduleTerms("617.25", canonical)


def test_unsupported_budget_passes_to_planner_without_triggering_allocation():
    message = "Бюджет 375 GBP. Лимит выпуска 11 изделий в неделю. Распредели бюджет. Доступно 4 часа в неделю."
    result = StrategyEvidence(
        budget=(ResourceQuote(source=message, quantity="375 GBP"),),
        weekly_hours=(ResourceQuote(source=message, quantity="4 часа в неделю"),),
        deliverables=(StrategyDeliverable(kind="budget_allocation", source="Распредели бюджет."),
                      StrategyDeliverable(kind="weekly_schedule", source="Доступно 4 часа в неделю.")),
    ).resolve(message, None)
    context = PlanningContext()
    decision = ExecutionPolicy().decide(intent(IntentKind.MARKETING_STRATEGY), context)
    adapted, scoped = OrchestratorAdapter().adapt(decision, context, message=message, strategy_evidence=result)
    assert adapted.strategy_schedule == (None, None, "4", None, None)
    assert adapted.strategy_requirements == ("resources", "weekly_schedule")
    assert any("Не распределяйте" in line for line in scoped.constraints)
    report = " ".join(adapted.resource_limits)
    assert "375 GBP" in report and "11 изделий в неделю" in report and "недоступно" in report


@pytest.mark.parametrize("quantities", [("375 GBP", "USD 170"), ("USD 170",), ("375 GBP и USD 170",), ()])
def test_mixed_currency_preserves_both_facts_without_selecting_or_adding(quantities):
    message = "Бюджет 375 GBP и USD 170. Лимит выпуска 11 изделий в неделю."
    result = _resolve(message, *quantities)
    assert result.missing == ("budget",)
    assert "375 GBP" in result.questions[0] and "170 USD" in result.questions[0]
    assert result.resources.budget is None
    assert result.schedule(None, ("budget_allocation",)).spending_limit is None
    assert result.production_limit == "11 изделий в неделю"


def test_disjoint_history_does_not_authorize_currency_conversion():
    history = "Бюджет 100 EUR."
    message = f"{history} Бюджет 375 GBP."
    result = _resolve(message, "100 EUR", "375 GBP", history=history)
    assert not result.questions and result.resources.budget == (375, "GBP")
    assert "EUR" not in " ".join(result.report(history))


@pytest.mark.parametrize("reserve,valid", [("£25", True), ("25 GBP", True), ("25 USD", False), ("£400", False)])
def test_reserve_must_fit_same_currency(reserve, valid):
    result = _resolve(f"Бюджет 375 GBP, включая резерв {reserve}.", "375 GBP")
    if valid:
        assert result.resources.included_reserve == 25
        assert "резерв — 25 GBP" in " ".join(result.report(None))
    else:
        assert result.missing == ("budget",) and result.resources.budget is None


@pytest.mark.parametrize("original,cropped", [
    ("1,375 GBP", "375 GBP"), ("1 375 GBP", "375 GBP"), ("GBP 375.25", "GBP 375"),
    ("CA$375", "$375"), ("£.50", "£.50"), ("0,001 EUR", "0,001 EUR"), ("-375 USD", "375 USD"),
])
def test_partial_or_malformed_budget_must_not_be_scheduled(original, cropped):
    result = _resolve(f"Бюджет {original}.", cropped)
    assert result.missing == ("budget",) and result.resources.budget is None


@pytest.mark.parametrize("text,quantity", [
    ("Бюджет: $500–600.", "$500"), ("Бюджет: USD 375 — 500.", "USD 375"),
    ("Бюджет £500,$300.", "$300"), ("Бюджет на рекламу 375 GBP и 40 USD.", "40 USD"),
    ("Бюджет $500 плюс £300.", "$500"),
])
def test_partial_proposal_cannot_select_an_endpoint_or_currency(text, quantity):
    result = _resolve(text, quantity)
    assert result.missing == ("budget",) and result.resources.budget is None


@pytest.mark.parametrize("text", [
    "CPL: 375 GBP и 200 AED, 10 лидов.", "CPL: £375 и 200 USD, 10 лидов.",
    "CPL: 200 USD и 10 BYN, 10 лидов.", "CPL: расходы 1,200 GBP, 10 лидов.",
])
def test_observed_cost_does_not_ignore_other_currency_or_guess_decimal_separator(text):
    with pytest.raises(ObservationsNeeded):
        observed_metrics(text)


@pytest.mark.parametrize("quantity,unit", [
    ("AED 1,200.40", "AED"), ("1.200,40 BYN", "BYN"), ("£1200.40", "£"),
    ("₸1’200.40", "₸"), ("د.إ 1200,40", "AED"), ("Br1200.40", "Br"),
])
def test_observed_cost_preserves_denomination(quantity, unit):
    result = observed_metrics(f"CPL: расходы {quantity}, 10 лидов.")
    assert result.rows[0][1] == f"1200,4/10 = 120,04 {unit}"


@pytest.mark.parametrize("text,quote", [
    ("Бюджет 375 GBP,200 USD.", "200 USD"),
    ("Бюджет 375 GBP, 200 USD, 5 часов в неделю.", "200 USD"),
    ("Бюджет 375 GBP и 200 USD на 4 недели.", "375 GBP"),
])
def test_mixed_budget_with_additional_constraints(text, quote):
    result = _resolve(text, quote)
    assert result.resources.budget is None
    assert "375 GBP" in result.questions[0] and "200 USD" in result.questions[0]


@pytest.mark.parametrize("spend", ["$375+£250", "375 GBP и 200 тенге"])
def test_unparsed_spend_cannot_disappear(spend):
    with pytest.raises(ObservationsNeeded):
        observed_metrics(f"CPL: расходы {spend}, 10 лидов.")
