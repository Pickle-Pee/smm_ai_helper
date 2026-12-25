"""Questions should identify the missing operand or the single supported target."""
import pytest

from app.marketing_copilot.api_contracts import ExecuteRequest
from app.marketing_copilot.application_contracts import ResultKind
from app.marketing_copilot.contracts import IntentKind
from app.marketing_copilot.http_context import current_entries
from app.marketing_copilot.presentation import clarification_actions
from tests.test_copilot_application import run, service
from tests.test_copilot_observed_metrics import calculate
from tests.test_module_executors import FakeModel, analyzer
from tests.test_w113_finance import chat


@pytest.mark.parametrize("text", [
    "Из 100 прохожих 10 подошли, 3 купили. Какая конверсия витрины из прохожих в подошедших?",
    "Из 75 слушателей 8 подписались. Какая конверсия?",
])
def test_unrecognized_conversion_stages_need_two_counts_in_both_paths(text):
    result = run(service(IntentKind.LEAD_FUNNEL_CALCULATION), text)
    assert result.kind is ResultKind.NEEDS_INPUT
    question, = clarification_actions(result.clarification, text)
    assert "этап" in question and "валют" not in question
    assert chat(text) == chat(text, workspace=False) == question
    example = question.split("«")[-1].split("»")[0]
    assert "15%" in calculate(example)
    assert "15%" in chat(example)


@pytest.mark.parametrize("kind", [IntentKind.COMPETITOR_ANALYSIS, IntentKind.COMPARATIVE_POSITIONING])
@pytest.mark.parametrize("prefix,expected", [("Сравни", "одного конкурента"), ("Compare", "one competitor")])
def test_explicit_competitors_prompt_for_selection_before_fetch(kind, prefix, expected):
    urls = ("https://first.example/menu", "https://second.example/menu")
    text = prefix + " " + " ".join(urls)
    payload = ExecuteRequest(request_key="comparison", message=text, competitor_urls=list(urls))
    model, site = FakeModel(), analyzer()
    result = run(service(kind, urls=urls, site=site, model=model), text, current_request=current_entries(payload))
    assert result.kind is ResultKind.NEEDS_INPUT
    assert result.clarification.code == "single_competitor_required"
    assert result.clarification.alternatives == (("one_competitor_url",),)
    question, = clarification_actions(result.clarification, text)
    assert expected in question
    site.analyze.assert_not_awaited()
    assert not model.calls
