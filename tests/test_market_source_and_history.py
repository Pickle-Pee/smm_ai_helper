"""Missing research evidence and cross-channel labels stay actionable and public."""
import pytest

from app.marketing_copilot.api_contracts import ExecuteRequest, Finding, Findings, ModuleResponse
from app.marketing_copilot.application_contracts import ResultKind
from app.marketing_copilot.contracts import IntentKind
from app.marketing_copilot.factory import build_marketing_copilot_service
from app.marketing_copilot.http_context import current_entries
from app.marketing_copilot.market_request import inline_sources
from app.marketing_copilot.presentation import clarification_actions
from app.module_registry import ToolCapability
from app.services.web_telegram_archive import copilot_sections
from bot import copilot_contracts, copilot_rendering
from tests.test_copilot_application import intent_model, run
from tests.test_module_executors import FakeModel, analyzer


@pytest.mark.parametrize("ok", [False, True])
@pytest.mark.parametrize("message,keywords", [
    ("Проанализируй рынок кофеен.", ("ссылк", "выдержк")),
    ("Analyze the local market.", ("link", "excerpt")),
])
def test_unusable_market_page_asks_for_replacement_before_generation(ok, message, keywords):
    url = "https://unavailable.example/report"
    message += " " + url
    model, site = FakeModel(), analyzer()
    site.analyze.return_value.url_summaries = [{"ok": ok, "status": 200 if ok else 404, "main_text_excerpt": "  "}]
    svc = build_marketing_copilot_service(intent_model=intent_model(IntentKind.MARKET_ANALYSIS, urls=(url,)),
        registry_version="1.3.0", module_model=model, market_analyzer=site)
    request = ExecuteRequest(request_key="market", message=message, context={"product": "Cafe"},
                             market_source_urls=[url])
    result = run(svc, message, current_request=current_entries(request),
                 available_tools=frozenset({ToolCapability.SITE_FETCH}))
    assert not model.calls
    site.analyze.assert_awaited_once_with(url)
    assert result.kind is ResultKind.NEEDS_INPUT
    assert result.clarification.alternatives == (("market_research_source",),)
    action, = clarification_actions(result.clarification, message)
    assert all(word in action for word in keywords)
    assert len(inline_sources(action)) == 1
    assert len(inline_sources(copilot_rendering.FIELDS["market_research_source"])) == 1
    assert url not in action and "404" not in action


@pytest.mark.parametrize("kind,topic,heading", [
    ("market_analysis", "market_definition", "Определение рынка"),
    ("competitor_analysis", "competitor_set", "Конкуренты"),
    ("positioning", "frame_of_reference", "Контекст выбора"),
    ("positioning", "unrecognized_internal_key", "Вывод исследования"),
])
def test_shared_history_translates_only_the_heading(kind, topic, heading):
    original = "Слова автора: market_definition и competitor_set."
    stored = ModuleResponse(result=Findings(kind=kind, findings=[
        Finding(topic=topic, text=original, kind="OBSERVATION", confidence="MEDIUM")]))
    wire = stored.model_dump_json()
    native = copilot_rendering.module(copilot_contracts.ModuleResponse.model_validate_json(wire).result)
    expected = heading + "\n" + original
    assert any(page.startswith(expected) for page in native)
    assert copilot_sections(stored) == [("Выводы анализа", expected)]
    assert stored.model_dump_json() == wire
