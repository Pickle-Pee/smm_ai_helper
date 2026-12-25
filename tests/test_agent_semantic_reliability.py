"""Production agent input, response decoding and presentation, with a stub transport."""
import asyncio
from datetime import date
import json
from unittest.mock import AsyncMock

import pytest

from app.agents import base, content_agent
from app.agents.promo_agent import PromoAgent
from app.agents.utils import safe_json_parse
from app.services.agent_runner import AgentRunner


class Today(date):
    @classmethod
    def today(cls):
        return cls(2028, 2, 28)


def run_plan(monkeypatch, response, days=3):
    monkeypatch.setattr(content_agent, "date", Today)
    model = AsyncMock(return_value=(json.dumps(response, ensure_ascii=False), {}))
    monkeypatch.setattr(base, "openai_chat", model)
    result = asyncio.run(AgentRunner().run("content", "Только для подписчиков", {
        "period": str(days), "channels": ["Telegram"], "materialize_count": 0,
    }, "test", 1200))
    model.assert_awaited_once()
    request = model.await_args.kwargs
    assert request["response_format"] == {"type": "json_object"}
    return result["content"], request["messages"]


ROW = {"date": "2028-03-01", "channel": "Telegram", "format": "пост", "topic": "Условия заказа"}


def test_object_plan_reaches_markdown(monkeypatch):
    text, messages = run_plan(monkeypatch, {"plan_items": [ROW]})
    assert "Условия заказа" in text
    assert '"plan_items"' in messages[0]["content"]
    assert "Только для подписчиков" in messages[1]["content"]


@pytest.mark.parametrize("days,last", [(3, "2028-03-01"), (14, "2028-03-12"), (60, "2028-04-27")])
def test_inclusive_plan_range_and_legacy_array(monkeypatch, days, last):
    text, messages = run_plan(monkeypatch, [ROW], days)
    assert "Условия заказа" in text
    assert "2028-02-28 — " + last in messages[1]["content"]


@pytest.mark.parametrize("payload", [
    {}, [], {"plan_items": []}, {"plan_items": [None]}, [dict(ROW, date="2028-02-27")],
    {"plan_items": [ROW, dict(ROW, date="2028-03-02")]}, {"plan_items": [dict(ROW, topic=" ")]},
])
def test_invalid_plan_never_publishes_an_empty_table_or_starts_post_generation(monkeypatch, payload):
    monkeypatch.setattr(content_agent, "date", Today)
    model = AsyncMock(return_value=(json.dumps(payload), {}))
    monkeypatch.setattr(base, "openai_chat", model)
    with pytest.raises(ValueError):
        asyncio.run(content_agent.ContentAgent().run({}, days=3))
    model.assert_awaited_once()


@pytest.mark.parametrize("value", ['Серия “Север”', "O’Neil", "кнопка ‘Пуск’"])
def test_valid_json_preserves_original_quotes(value):
    raw = json.dumps({"copy": value}, ensure_ascii=False)
    assert safe_json_parse(raw)["copy"] == value
    assert safe_json_parse("Текст " + raw + " конец")["copy"] == value


def test_promo_zero_budget_is_not_missing(monkeypatch):
    model = AsyncMock(return_value=("{}", {}))
    monkeypatch.setattr(base, "openai_chat", model)
    asyncio.run(PromoAgent().run({"budget": 0}))
    model.assert_awaited_once()
    assert "Бюджет: 0" in model.await_args.kwargs["messages"][1]["content"]


def test_typographic_json_delimiters_preserve_array_shape():
    assert safe_json_parse('[{“topic”: “Север”}]') == [{"topic": "Север"}]


def test_negative_materialization_cannot_trigger_extra_calls(monkeypatch):
    monkeypatch.setattr(content_agent, "date", Today)
    model = AsyncMock(return_value=(json.dumps([ROW, dict(ROW, topic="Проверка")]), {}))
    monkeypatch.setattr(base, "openai_chat", model)
    result = asyncio.run(content_agent.ContentAgent().run({"materialize_count": -1}, days=3))
    assert not result["posts"]
    model.assert_awaited_once()


def test_materialize_only_displayed_examples(monkeypatch):
    monkeypatch.setattr(content_agent, "date", Today)
    rows = [dict(ROW, topic=f"Публикация {i}") for i in range(6)]
    model = AsyncMock(side_effect=[(json.dumps({"plan_items": rows}), {})] + [
        (json.dumps({"body": f"Пример {i}"}), {}) for i in range(6)])
    monkeypatch.setattr(base, "openai_chat", model)
    result = asyncio.run(content_agent.ContentAgent().run({"materialize_count": 100}, days=3))
    assert len(result["posts"]) == 3
    assert model.await_count == 4


def test_empty_post_does_not_publish_a_placeholder_or_retry(monkeypatch):
    monkeypatch.setattr(content_agent, "date", Today)
    model = AsyncMock(side_effect=[(json.dumps({"plan_items": [ROW]}), {}), ("{}", {})])
    monkeypatch.setattr(base, "openai_chat", model)
    with pytest.raises(ValueError):
        asyncio.run(content_agent.ContentAgent().run({}, days=3))
    assert model.await_count == 2


@pytest.mark.parametrize("channel", ["VK", "Telegram и VK", "", None])
def test_content_plan_cannot_switch_the_requested_channel(monkeypatch, channel):
    with pytest.raises(ValueError):
        run_plan(monkeypatch, {"plan_items": [dict(ROW, channel=channel)]})


def test_content_channel_alias_is_recognized(monkeypatch):
    text, _ = run_plan(monkeypatch, {"plan_items": [dict(ROW, channel="Телеграм")]})
    assert "Условия заказа" in text


def test_explicit_text_channel_supersedes_fallback(monkeypatch):
    monkeypatch.setattr(content_agent, "date", Today)
    model = AsyncMock(return_value=(json.dumps({"plan_items": [dict(ROW, channel="ВКонтакте")]}), {}))
    monkeypatch.setattr(base, "openai_chat", model)
    result = asyncio.run(content_agent.ContentAgent().run({
        "task_description": "Контент-план. Только VK.", "materialize_count": 0,
    }, days=3))
    assert "ВКонтакте" in result["raw_plan_markdown"]
    model.assert_awaited_once()


def test_explicit_text_scope_rejects_default_channel(monkeypatch):
    monkeypatch.setattr(content_agent, "date", Today)
    model = AsyncMock(return_value=(json.dumps({"plan_items": [ROW]}), {}))
    monkeypatch.setattr(base, "openai_chat", model)
    with pytest.raises(ValueError, match="Unexpected content plan channel"):
        asyncio.run(content_agent.ContentAgent().run({"task_description": "Только VK."}, days=3))
    model.assert_awaited_once()
