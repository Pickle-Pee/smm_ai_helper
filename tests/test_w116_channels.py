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
