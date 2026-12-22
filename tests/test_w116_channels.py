"""Regression cases for independent review of scoped Mentor prose."""
import pytest

from tests.test_w113_actions import action, check


@pytest.mark.parametrize("structured", [False, True])
@pytest.mark.parametrize("text,actions,blocked", [
    ("Расскажите об акции на странице ВК.", [], True),
    ("Дайте объявление в ВК.", [], True),
    ("Опубликуйте в Telegram разбор рекламы ВК.", [action("telegram", topics=["vk"])], False),
])
def test_reported_channels(text, actions, blocked, structured):
    check([text], actions, blocked, structured=structured)
