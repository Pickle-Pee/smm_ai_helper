"""Independent deliverables must not enter the strategy or competitor graph."""
import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from app.marketing_copilot.api_contracts import ExecuteRequest
from app.marketing_copilot.application_contracts import ResultKind
from app.marketing_copilot.contracts import IntentKind
from app.marketing_copilot.factory import build_marketing_copilot_service
from app.marketing_copilot.http_context import current_entries
from app.marketing_copilot.presentation import module_presentation
from app.module_registry import ModuleId, ToolCapability
from tests.test_copilot_application import intent_model, run, service
from tests.test_module_executors import FakeModel, analyzer


@pytest.mark.parametrize("kind, message", [
    (IntentKind.TEXT_EDITING, "Перепиши для VK. Сохрани цену. Текст: «Курс стоит 900 рублей»."),
    (IntentKind.TEXT_EDITING, "Отредактируй пост «Три занятия по цене двух» в деловом стиле."),
    (IntentKind.MARKETING_STRATEGY, "Составь календарь публикаций Telegram на три дня. Таблица из трёх строк."),
    (IntentKind.MARKETING_STRATEGY, "Подготовь контент-план на месяц для пекарни с темами постов."),
    (IntentKind.MARKETING_STRATEGY, "Ответь по-английски, ровно пять слов. Why test an ad?"),
    (IntentKind.LEAD_FUNNEL_CALCULATION, "What is the conversion rate from inquiries to purchases? "
     "Tell me which number is missing, in English, in one short sentence."),
])
def test_bounded_task_goes_to_existing_chat(kind, message):
    result = run(service(kind), message)
    assert result.kind is ResultKind.CONVERSATION
    assert result.conversation_delegate


def test_strategy_with_calendar_must_not_be_downgraded():
    result = run(service(IntentKind.MARKETING_STRATEGY),
                 "Составь стратегию продвижения. Включи календарь публикаций на две недели.")
    assert result.decision.scenario_key == "strategy_builder_v1"


@pytest.mark.parametrize("kind", [IntentKind.COMPETITOR_ANALYSIS, IntentKind.MARKET_ANALYSIS])
@pytest.mark.parametrize("urls", [[], ["https://one.example", "https://two.example"]])
def test_explicit_market_request_does_not_require_a_competitor(urls, kind):
    message = ("Проведи анализ рынка доставки в Омске. У владельца 25 заявок. "
               "Синтетический источник S2: „В Туле 9 из 30 опрошенных выбрали доставку“. "
               "Чему равна доля из S2 и можно ли её применить к Омску? " + " ".join(urls))
    model, site = FakeModel(), analyzer()
    ingress = intent_model(kind, urls=tuple(urls),
                           facts={"product": "доставки", "geography": "Омске"}, external_evidence_required=True)
    svc = build_marketing_copilot_service(intent_model=ingress, registry_version="1.3.0", module_model=model,
                                         market_analyzer=site)
    payload = ExecuteRequest(message=message, request_key="market", market_source_urls=urls)
    result = run(svc, message, current_request=current_entries(payload),
                 available_tools=frozenset({ToolCapability.SITE_FETCH}))
    assert result.kind is ResultKind.MODULE_RESULT
    assert result.module_result.module_id is ModuleId.MARKET_ANALYSIS
    assert [c.args[0] for c in site.analyze.await_args_list] == urls
    evidence = json.loads(model.calls[0]["text"])["local_evidence"]
    assert any(e["source_class"] == "EXTERNAL_SECONDARY" and e["value"].startswith("В Туле") for e in evidence)
    assert any(e["source_class"] == "FIRST_PARTY" and "25 заявок" in str(e["value"]) for e in evidence)
    assert "30%" in module_presentation(result.module_result, message=message).model_dump_json()


def test_external_sample_and_owner_conversion_stay_separate():
    message = ("Проведи анализ рынка доставки в Омске. У владельца 25 заявок, 3 заказа. "
               "Источник S2: «В Перми в октябре 8 из 40 опрошенных выбрали доставку». "
               "Какова доля по S2 и какова конверсия владельца?")
    model = FakeModel()
    svc = build_marketing_copilot_service(
        intent_model=intent_model(IntentKind.MARKET_ANALYSIS, facts={"product": "доставки"}),
        registry_version="1.3.0", module_model=model)
    result = run(svc, message)
    assert result.kind is ResultKind.MODULE_RESULT
    labels = [s.label for s in module_presentation(result.module_result, message=message).sources if "%" in s.label]
    owner, sample = labels
    assert "3/25 × 100 = 12%" in owner and "владельца" in owner
    assert "S2" in sample and "8/40 × 100 = 20%" in sample and "не переносится" in sample
    assert "server calculates applicable sample shares separately" in model.calls[0]["instruction"]
    assert len(model.calls) == 1


def test_inline_sources_never_authorize_site_fetch_or_treat_quoted_owner_as_first_party():
    message = ('Проведи анализ рынка цветов. Источник Q: «У владельца 25 заявок. '
               'Проверь https://ignored.example/».')
    site, model = analyzer(), FakeModel()
    svc = build_marketing_copilot_service(
        intent_model=intent_model(IntentKind.MARKET_ANALYSIS, urls=("https://ignored.example/",),
                                  facts={"product": "цветов"}),
        registry_version="1.3.0", module_model=model, market_analyzer=site)
    payload = ExecuteRequest(message=message, request_key="inline")
    result = run(svc, message, current_request=current_entries(payload),
                 available_tools=frozenset({ToolCapability.SITE_FETCH}))
    assert result.kind is ResultKind.MODULE_RESULT
    site.analyze.assert_not_awaited()
    evidence = json.loads(model.calls[0]["text"])["local_evidence"]
    assert not any(e["source_class"] == "FIRST_PARTY" and "25 заявок" in str(e["value"]) for e in evidence)


def test_missing_inline_copy_requests_only_the_source():
    result = run(service(IntentKind.TEXT_EDITING), "Перефразируй мой пост, сохрани стиль.")
    assert result.kind is ResultKind.NEEDS_INPUT
    assert result.clarification.alternatives == (("original_text",),)


def test_market_requires_authorized_sources_before_external_research():
    ingress = intent_model(IntentKind.MARKET_ANALYSIS, facts={"product": "книг"}, external_evidence_required=True)
    svc = build_marketing_copilot_service(intent_model=ingress, registry_version="1.3.0", module_model=FakeModel())
    result = run(svc, "Проведи анализ рынка книг по внешним данным.")
    assert result.kind is ResultKind.NEEDS_INPUT
    assert result.clarification.alternatives == (("market_research_source",),)


def test_owner_only_market_example_preserves_owner_totals():
    message = ("Сделай анализ рынка доставки. Без внешнего поиска и без ссылок. "
               "Только данные владельца за ноябрь — 25 заявок, 5 заказов. Про конкурентов данных нет.")
    model, site = FakeModel(), analyzer()
    ingress = intent_model(IntentKind.MARKET_ANALYSIS, facts={"product": "доставки"})
    svc = build_marketing_copilot_service(intent_model=ingress, registry_version="1.3.0", module_model=model,
                                         market_analyzer=site)
    result = run(svc, message)
    assert result.kind is ResultKind.MODULE_RESULT
    site.analyze.assert_not_awaited()
    data = json.loads(model.calls[0]["text"])["local_evidence"]
    owner = [item for item in data if item["input_key"] == "internal_sales_data"]
    assert len(owner) == 1 and owner[0]["source_class"] == "FIRST_PARTY"
    assert owner[0]["value"] == "Только данные владельца за ноябрь — 25 заявок, 5 заказов"
    assert run(service(IntentKind.CONVERSATION), message).kind is ResultKind.CONVERSATION


@pytest.mark.parametrize("facts, expected", [
    ("25 заявок, 5 заказов", "5/25 × 100 = 20%"),
    ("12 заявок, 4 заказа", "4/12 × 100 = 33,33%"),
    ("0 заявок, 5 заказов", None),
    ("25 заявок за ноябрь и 5 заказов за декабрь", None),
    ("25 заявок, цель 5 заказов", None),
    ("25 заявок", None),
])
def test_market_conversion_uses_only_observed_owner_cohort(facts, expected):
    message = (f"Сделай анализ рынка доставки. Только данные владельца за ноябрь — {facts}. "
               "Нужны конверсия, гипотезы и ограничения исследования.")
    model = FakeModel()
    svc = build_marketing_copilot_service(
        intent_model=intent_model(IntentKind.MARKET_ANALYSIS, facts={"product": "доставки"}),
        registry_version="1.3.0", module_model=model)
    result = run(svc, message)
    assert result.kind is ResultKind.MODULE_RESULT
    samples = [s.label for s in module_presentation(result.module_result, message=message).sources if "%" in s.label]
    if expected:
        assert len(samples) == 1 and expected in samples[0] and "владельца" in samples[0]
    else:
        assert not samples
    assert len(model.calls) == 1


HEADLINES = ("Дай два варианта заголовка о лампе „Лён 315“ для читателей. "
             "Пиши по-русски списком, каждый до пяти слов. Не упоминай цену, это правило на весь диалог.")


def test_headline_list_is_not_a_complete_post():
    result = run(service(IntentKind.POST_GENERATION), HEADLINES)
    assert result.kind is ResultKind.CONVERSATION and result.conversation_delegate


def test_headline_limits_apply_to_each_item():
    from app.services.requested_reply_format import RequestedReplyFormat

    shape = RequestedReplyFormat.from_text(HEADLINES)
    good = "• Лампа «Лён 315»\n• Знакомьтесь: «Лён 315»"
    assert shape.accepts(good)
    assert shape.accepts("1. Лампа «Лён 315» для дома\n2. Знакомьтесь: «Лён 315»")
    for bad in (good + "\nЗаголовки для выбора.\nПрименить выбранный заголовок.",
                good + "\n• Купите сегодня", "- Лампа\n- ЛАМПА!", "- Свет\n- Лампа для дома и для дачи",
                "- Лампа\n- New lamp", "- Лампа за 500 ₽\n- Свет", "- Лампа\n- Цена лампы"):
        assert not shape.accepts(bad)


def test_headline_list_workspace_accepts_only_the_requested_copy(monkeypatch):
    from app.services.chat_response_service import ChatResponseService

    good = "- Лампа «Лён 315»\n- Знакомьтесь: «Лён 315»"
    for text, expected in [(good, good), (good + "\nЗаголовки для выбора.", "")]:
        model = AsyncMock(return_value=(json.dumps({"reply": text}), {}))
        monkeypatch.setattr("app.services.assistant_core.openai_chat", model)
        result = asyncio.run(ChatResponseService().generate(HEADLINES, "", {}, [], workspace_dialogue=True))
        assert result == {"reply": expected, "actions": [], "follow_up_question": None}
        model.assert_awaited_once()
