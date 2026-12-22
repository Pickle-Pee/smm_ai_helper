"""Regression cases for independent review of scoped Mentor prose."""
import json
from pathlib import Path

import pytest

from app.marketing_copilot.channel_scope import valid_publications
from app.marketing_copilot.mentor_contracts import PublicationAction

from tests.test_w113_actions import action, check


@pytest.mark.parametrize("structured", [False, True])
@pytest.mark.parametrize("text,actions,blocked", [
    ("Расскажите об акции на странице ВК.", [], True),
    ("Дайте объявление в ВК.", [], True),
    ("Опубликуйте в Telegram разбор рекламы ВК.", [action("telegram", topics=["vk"])], False),
])
def test_reported_channels(text, actions, blocked, structured):
    check([text], actions, blocked, structured=structured)

CASES = [json.loads(line) for line in Path(__file__).with_name("w116_channels.jsonl").read_text(
    encoding="utf-8",
).splitlines()]


@pytest.mark.parametrize("case", CASES, ids=lambda row: f"{row['group']}-{row['id']}")
def test_semantic_corpus(case):
    actions = [PublicationAction(**item) for item in case["actions"]]
    assert valid_publications(case["prose"], actions, "Только Telegram.") is case["valid"]

@pytest.mark.parametrize("text,actions,valid", [
    ("Опубликуйте объявление в ВК, в Telegram нельзя.", [], False),
    ("Опубликуйте анонс в ВК, это не запрещено.", [], False),
    ("Опубликуйте в ТГ, а перед выходными в ВК.", [action("telegram", topics=["vk"])], False),
    ("Скопируйте обзор из ВК в Telegram.", [action("telegram", kind="copy")], False),
    ("Скопируйте пост о скидках из ВК в Telegram.",
     [action("telegram", kind="copy", sources=["vk"])], True),
    ("Объявление дайте в ВК.", [], False),
    ("Разместите пост в ТГ и ВК — отправьте мне ссылку.",
     [action("telegram", topics=["vk"])], False),
    ("Разместить анонс в ВК не запрещено.", [], False),
    ("В ВК размещать объявления запрещается.", [], True),
    ("В ТГ разместите фото, а в ВК не публикуйте.", [action("telegram")], True),
    ("В ТГ разместите фото, в ВК опубликуйте расписание.",
     [action("telegram"), action("vk")], True),
    ("Опубликуйте в ТГ и ВК анонс.", [action("telegram"), action("vk")], False),
])
def test_review_role_boundaries(text, actions, valid):
    claims = [PublicationAction(**item) for item in actions]
    assert valid_publications([text], claims, "Только Telegram и ВК.") is valid

@pytest.mark.parametrize("negative", [True, False])
def test_second_predicate_owns_the_entire_fronted_list(negative):
    qualifier = "не " if negative else ""
    text = f"В ТГ разместите фото, а в ВК и Instagram {qualifier}опубликуйте расписание."
    items = [action("telegram")]
    if not negative:
        items.append(action("vk", "instagram"))
    assert valid_publications([text], [PublicationAction(**item) for item in items],
                              "Только ТГ, ВК и Instagram.")

@pytest.mark.parametrize("text,targets", [
    ("Опубликуйте в Telegram и в ВК — не дублируйте в Facebook.", ["telegram", "vk"]),
    ("В ТГ разместите фото, а в ВК — не публикуйте расписание.", ["telegram"]),
    ("Не публикуйте в Telegram и в ВК разместите объявление.", ["vk"]),
    ("Не копируйте из ВК и в Instagram выложите ролик.", ["instagram"]),
    ("Опубликуйте в Telegram и в ВК не размещайте объявление.", ["telegram"]),
])
def test_predicate_polarity(text, targets):
    from app.marketing_copilot.channel_scope import publication_targets

    assert sorted(publication_targets(text)) == sorted(targets)


@pytest.mark.parametrize("text,valid", [
    ("Post a report about conversions via VK on Telegram.", True),
    ("Publish on Telegram an analysis about orders via VK.", True),
    ("Publish a report about orders on Telegram and via VK.", False),
])
def test_report_subject_and_independent_delivery(text, valid):
    claims = [PublicationAction(**action("telegram", topics=["vk"]))]
    assert valid_publications([text], claims, "Only Telegram.") is valid
