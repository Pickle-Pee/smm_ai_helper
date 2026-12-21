"""Frozen before implementation. Exercise only deterministic production boundaries."""
import asyncio
import csv
from pathlib import Path

import pytest

from app.marketing_copilot.channel_scope import current_channel_scope, outside_channels
from app.marketing_copilot.execution_policy import requested_calendar_duration
from app.marketing_copilot.mentor import MentorAnswerRejected
from app.marketing_tools.observed_metrics import ObservationsNeeded, observed_metrics
from app.services.brand_context_scope import excludes_saved_brand

from tests.test_mentor_strategy_limits import _service

SCOPE = "Только Telegram."
with Path(__file__).with_name("w112_holdout.csv").open(encoding="utf-8", newline="") as stream:
    CASES = list(csv.DictReader(stream))


def evaluate(probe, text):
    if probe == "ratio":
        try:
            metrics = observed_metrics(text)
        except ObservationsNeeded:
            return "none"
        return metrics.rows[0][1].split()[0] if metrics else "none"
    if probe == "calendar":
        return requested_calendar_duration(text)
    if probe == "override_vk":
        scope = current_channel_scope(dict(channel_scope=SCOPE, dialogue=[], current_question=text))
        result = not outside_channels("Разместите пост в ВК.", scope)
    elif probe == "blocked":
        result = outside_channels(text, SCOPE)
    else:
        assert probe == "isolated"
        result = excludes_saved_brand(text)
    return "yes" if result else "no"


@pytest.mark.parametrize("row", CASES, ids=lambda row: row["id"])
def test_frozen_business_boundary(row):
    assert evaluate(row["probe"], row["text"]) == row["expected"]


@pytest.mark.parametrize("text,blocked", [
    ("В ВК обязательно разместите пост.", True),
    ("Публикацию в ВК запланируйте на завтра.", True),
    ("Опубликуйте в Telegram пост о том, как удалить аккаунт в ВК.", False),
    ("Опубликуйте в Telegram пост про рекламу в ВК.", False),
], ids=["TL1", "TL2", "TL3", "TL4"])
def test_reproduction(text, blocked):
    assert outside_channels(text, SCOPE) is blocked
    service, operation = _service("Что делать?", text, channels=SCOPE)
    if blocked:
        with pytest.raises(MentorAnswerRejected):
            asyncio.run(operation)
        assert service._finish_question.await_args.kwargs["rejected"]
    else:
        assert asyncio.run(operation).paragraphs == [text]
    service.model_call.assert_awaited_once()


@pytest.mark.parametrize("text,blocked", [
    ("Опубликуйте в Telegram пост об акции и этот же пост в ВК.", True),
    ("Опубликуйте в Telegram пост о продаже, его копию — в ВК.", True),
    ("У конкурента в ВК была акция, в Telegram разместите пост.", False),
    ("Пост про рекламу в ВК опубликуйте в Telegram.", False),
    ("Опубликуйте в Telegram пост о том, как разместить рекламу в ВК.", False),
    ("Не публикуйте в ВК и разместите только в Telegram.", False),
    ("Опубликуйте пост о том, как разместить рекламу в ВК.", True),
    ("Опубликуйте в Telegram пост о том, как вести блог, а в ВК — опрос.", True),
    ("Прежний совет актуален: «Разместите анонс в ВК».", True),
    ("Опубликуйте в Telegram пост про рекламу в ВК. Продублируйте в ВК.", True),
    ("У конкурента в ВК много отзывов, опубликуйте анонс в Telegram.", False),
    ("Опубликуйте в Telegram пост о рекламе и продажах в ВК.", False),
    ("Опубликуйте пост про рекламу в ВК в Telegram.", False),
    ("Publish on Telegram a story about how to use VK.", False),
    ("Опубликуйте в Telegram пост о рекламе и завтра в ВК.", True),
    ("Опубликуйте пост про рекламу в Telegram в ВК.", True),
    ("Publish a story about how to use VK.", True),
    ("Опубликуйте в Telegram пост о скидках — дубль в ВК.", True),
    ("Опубликуйте в Telegram пост о скидках плюс копию в ВК.", True),
    ("Опубликуйте в Telegram пост о распродаже, затем его точную копию утром в ВК.", True),
], ids=[f"review{i}" for i in range(1, 21)])
def test_review_contrasts(text, blocked):
    assert outside_channels(text, SCOPE) is blocked
