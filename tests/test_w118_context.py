"""Exercise the actual fact extraction, scoped chat orchestration and assistant input."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.chat_context_service import ChatContextService
from app.services.chat_memory_service import ChatMemoryService
from app.services.chat_response_service import ChatResponseService
from tests.test_chat_service import build_service
from tests.test_w113_finance import chat
from tests.test_w117_finance import turns


@pytest.mark.parametrize("placeholder", [False, True])
def test_scoped_chat_preserves_unedited_fields_and_brand_on_restore(monkeypatch, placeholder):
    states = {}
    captured = []
    profiles = {"a": {"audience": "семьи", "brand_name": "Альфа"}, "b": {"brand_name": "Бета"}}

    async def conversation(key):
        return states.setdefault(key, SimpleNamespace(facts_json={}, summary=""))

    async def assistant(**kwargs):
        captured.append(json.loads(kwargs["messages"][-1]["content"].split("INPUT_JSON:")[-1]))
        return json.dumps({"reply": "План готов.", "actions": [], "follow_up_question": None}), {}

    monkeypatch.setattr("app.services.chat_service.scope_guard", AsyncMock(return_value=(True, None)))
    monkeypatch.setattr("app.services.chat_context_service.update_summary", AsyncMock(return_value=""))
    monkeypatch.setattr("app.services.assistant_core.openai_chat", assistant)
    monkeypatch.setattr("app.services.chat_response_service.qc_shorten", AsyncMock(side_effect=lambda x: x))
    model = AsyncMock()
    monkeypatch.setattr("app.services.facts_extractor.openai_chat", model)
    expected = dict(product_description="Курсы", audience="Студенты", constraints="Бюджет 50000 ₽",
                    geo="онлайн по России", channels=["ВК"])
    for brand, message, delta in [
        ("a", "Курсы. Москва. Бюджет 50000 ₽. Только ВК.",
         dict(product_description="Курсы", geo="Москва", constraints="Бюджет 50000 ₽", channels=["ВК"])),
        ("a", "География — Санкт-Петербург.", dict(geo="Санкт-Петербург")),
        ("a", "Работаем только онлайн по России.", dict(geo="онлайн по России")),
        ("a", "Теперь аудитория — Студенты.", dict(audience="Студенты")),
        ("b", "Продукт — Печенье.", dict(product_description="Печенье")),
        ("a", "А если в Омске?", dict(geo="Омске")),
        ("a", "Пример: «География — Псков».", dict(geo="Псков")),
        ("a", "Что дальше?", {}),
    ]:
        service, memory, *_ = build_service()
        memory.get_or_create_conversation = conversation
        service.chat_context_service = ChatContextService(AsyncMock())
        service.chat_response_service = ChatResponseService()
        if placeholder:
            delta = {"channels": [], "geo": None, "audience": "", **delta}
        model.return_value = (json.dumps({"facts": delta}), {})
        key = ChatMemoryService.generation_scope("tg:7:new:1", {"project_id": brand})
        asyncio.run(service.handle("tg:7", message, memory_user_id=key, selected_brand=profiles[brand]))
        facts = captured[-1]["facts_json"]
        assert facts["brand_name"] == profiles[brand]["brand_name"]
        if brand == "b":
            assert facts["product_description"] == "Печенье" and "geo" not in facts
        elif len(captured) >= 4:
            assert expected.items() <= facts.items()
            assert expected.items() <= states[key].facts_json.items()
        else:
            assert facts["geo"] == ["Москва", "Санкт-Петербург", "онлайн по России"][len(captured)-1]
    assert profiles["a"]["audience"] == "семьи"


def test_repeated_funnel_after_independent_role_edits():
    history = []
    for message, formula in [
        ("Конверсия: 100 заявок и 20 продаж.", "20/100"),
        ("Поправка: 15 продаж.", "15/100"),
        ("Конверсия?", "15/100"),
        ("Исправляю: 75 заявок.", "15/75"),
        ("Конверсия?", "15/75"),
    ]:
        assert formula in chat(message, turns(*history))
        history.append(message)


@pytest.mark.parametrize("message,key,prior,delta,expected", [
    ("Наш бренд — «Астра».", "brand_name", "Роза", "Астра", "Астра"),
    ("Цена 15000 ₽.", "pricing", "300 ₽", "5000 ₽", "300 ₽"),
    ("Больше не используем Telegram.", "channels", ["ВК"], ["Telegram"], ["ВК"]),
    ("Если бюджет 70000 ₽, составь план.", "constraints", "50000 ₽", "70000 ₽", "50000 ₽"),
    ("Например, Омск.", "geo", None, "Омск", None),
])
def test_extraction_rejects_misleading_values(monkeypatch, message, key, prior, delta, expected):
    from app.services.facts_extractor import extract_facts

    model = AsyncMock(return_value=(json.dumps({"facts": {key: delta}}), {}))
    monkeypatch.setattr("app.services.facts_extractor.openai_chat", model)
    result = asyncio.run(extract_facts({key: prior}, message, [{"ok": True, "title": "Сайт"}]))
    assert result["facts"][key] == expected


def test_business_context_survives_incomplete_calculation(monkeypatch):
    from app.services import workspace_dialogue as dialogue

    monkeypatch.setattr(dialogue, "workspace_dialogue_enabled", lambda: True)
    monkeypatch.setattr(dialogue, "_accepted_text", lambda _: "CPL 1000 ₽")
    scope = SimpleNamespace(owner_id=1, thread_id="t", request_key="r", project_id="p", org_id="o",
                            brand_version=1, membership_version=1)
    message = SimpleNamespace(id="a", generation_context={"scope": {}}, input_json={"message":
        "Аудитория: мамы; География: Самара. Продукт: курсы, бюджет двадцать тысяч рублей. Цена 1000 ₽."})
    rows = [(None, SimpleNamespace(kind="NEEDS_INPUT")), (message, SimpleNamespace(id="b", kind="CHAT_REPLY"))]
    db = SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(all=lambda: rows)))
    selected = asyncio.run(dialogue.select_dialogue(db, scope))
    assert dialogue.provider_history(selected) == [
        {"role": "user", "text": "Аудитория: мамы;\nГеография: Самара."}, {"role": "assistant", "text": ""},
    ]


def test_profile_channels_do_not_return_after_withdrawal(monkeypatch):
    from app.services.brand_profile_service import BrandProfileService
    from app.services.facts_extractor import extract_facts

    profile = {"channels": ["Telegram", "ВК"]}
    monkeypatch.setattr("app.services.facts_extractor.openai_chat", AsyncMock(return_value=("{}", {})))
    facts = {}
    for message, expected in [
        ("Больше не используем Telegram.", ["ВК"]),
        ("Добавьте YouTube.", ["ВК", "YouTube"]),
        ("Без ВК и YouTube.", []),
        ("Что теперь?", []),
        ("Только Telegram.", ["Telegram"]),
    ]:
        facts = asyncio.run(extract_facts(facts, message, profile_channels=profile["channels"]))["facts"]
        assert BrandProfileService.merge_context(profile, facts)["channels"] == expected
    assert profile["channels"] == ["Telegram", "ВК"]
