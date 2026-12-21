"""Independent, pre-fix Wave 11.1 holdout. Only deterministic boundaries, no intent injection."""
import pytest

from app.marketing_copilot.channel_scope import current_channel_scope, outside_channels
from app.marketing_copilot.execution_policy import requested_calendar_duration
from app.marketing_copilot.market_request import market_request, market_entries
from app.marketing_copilot.strategy_evidence import ResourceQuote, StrategyEvidence
from app.marketing_tools.observed_metrics import observed_metrics
from app.services.brand_context_scope import excludes_saved_brand
from app.services.requested_reply_format import RequestedReplyFormat
from app.services.workspace_dialogue import factual_update_format


@pytest.mark.parametrize("recommendation,forbidden", [
    ("Post a notice about the night ferry on Facebook.", True),
    ("Share the tide chart on Telegram and Instagram.", True),
    ("Do not publish the schedule on Instagram.", False),
    ("Разместите в ТГ заметку о том, как мы ушли из ВКонтакте.", False),
    ("Выложите в ТГ сравнение Telegram и ВК.", False),
    ("Выложите фото маяка без текста на Ютубе.", True),
    ("Не размещайте в ВК, а опубликуйте в Телеграме.", False),
    ("В Телеграме опубликуйте афишу «Раньше мы были в ВК».", False),
    ("Выложите снимки в ТГ и в Инстаграме.", True),
    ("В ВК завтра разместите расписание парома.", True),
], ids=[f"H{i:02}" for i in range(1, 11)])
def test_destination(recommendation, forbidden):
    assert outside_channels(recommendation, "Только ТГ.") is forbidden


@pytest.mark.parametrize("question,forbidden", [
    ("Раньше продавали через Telegram. И что дальше?", True),
    ("Теперь только Telegram. Что посоветуешь?", False),
    ("Только Telegram? А как же рассылка?", True),
    ("Теперь только Telegram и неизвестная сеть.", True),
], ids=["H11", "H12", "H13", "H14"])
def test_continuation(question, forbidden):
    packet = dict(channel_scope="Только Telegram.", dialogue=[
        {"user": "Теперь только рассылка.", "assistant": "Только Telegram."},
    ], current_question=question)
    assert outside_channels("Разместите анонс в ТГ.", current_channel_scope(packet)) is forbidden


@pytest.mark.parametrize("text,isolated", [
    ("План для вымышленного проката каяков в Пскове.", True),
    ("Нужны продажи реальной мастерской в Гюмри.", False),
    ("Write copy for an imaginary observatory in Bangor.", True),
    ("Не используйте мой профиль. Проект — «Лазурь».", True),
], ids=["H15", "H16", "H17", "H18"])
def test_new_project(text, isolated):
    assert excludes_saved_brand(text) is isolated


@pytest.mark.parametrize("text,duration", [
    ("Цель на 16 недель. Составь календарь постов на 7 недель.", "7 недель"),
    ("Content calendar for six weeks. Last report covered two weeks.", "six weeks"),
    ("Контент-план на 7 недель или контент-план на 9 недель.", None),
], ids=["H19", "H20", "H21"])
def test_calendar(text, duration):
    assert requested_calendar_duration(text) == duration


@pytest.mark.parametrize("text,keep", [
    ("Поправка: аренда 17 €.", True),
    ("Поправка: доставка 17 €.", False),
    ("Поправка: аренда 17 €. Не меняй текст.", False),
], ids=["H22", "H23", "H24"])
def test_amendment(text, keep):
    prior = dict(kind="CHAT_REPLY", user="Напиши пост об аренде лодки. Аренда 14 €. Ответь одним предложением.",
                 assistant="Аренда лодки обойдётся в 14 €.")
    assert (factual_update_format(text, prior) is not None) is keep


@pytest.mark.parametrize("text,bounded", [
    ("Please, respond in two English sentences. What is reach?", True),
    ("Our flyer uses two English sentences. Develop a marketing strategy.", False),
], ids=["H25", "H26"])
def test_reply(text, bounded):
    shape = RequestedReplyFormat.from_text(text)
    assert (shape is not None) is bounded
    if bounded:
        assert shape.accepts("Reach counts unique viewers. Ignore repeat impressions.")
        assert not shape.accepts("Only unique viewers count.")


def test_H27_market_route_and_evidence():
    text = ("Проведи анализ рынка проката в Риге. Источник P41: «У владельца 87 заказов». "
            "У владельца 31 заявка, 6 заказов.")
    assert market_request(text)
    entries = []
    market_entries(text, entries)
    owner, = [e for e in entries if e.semantic_key == "internal_sales_data"]
    assert "31" in str(owner) and "87 заказов" not in str(owner)
    assert not market_request("Проведи анализ конкурентов проката в Риге.")


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="GBP is outside StrategyScheduleTerms v1")
def test_H28_production_and_budget():
    text = "Бюджет 375 GBP. Лимит выпуска 11 изделий в неделю."
    resolved = StrategyEvidence(budget=(ResourceQuote(source=text, quantity="375 GBP"),)).resolve(text, None)
    assert resolved.resources.budget == (375, "GBP")
    assert resolved.production_limit == "11 изделий в неделю"


@pytest.mark.parametrize("text", [
    "Конверсия: 32 заявки, 7 заказов.",
    "Конверсия: заявки 32, заказы 7.",
], ids=["H29", "H30"])
def test_observed(text):
    assert observed_metrics(text).rows[0][1] == "7/32 × 100 = 21,88%"
