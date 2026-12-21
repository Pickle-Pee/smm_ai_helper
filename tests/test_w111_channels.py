"""The TL reproduction, semantic variants and contrasts through Case Mentor."""
import asyncio
import json

import pytest

from app.marketing_copilot.channel_scope import current_channel_scope, outside_channels
from app.marketing_copilot.mentor import MentorAnswerRejected
from tests.test_mentor_strategy_limits import _mock_declarations, _service

SCOPE = "Только Telegram."
CASES = [
    ("Опубликуйте пост в ВК.", True),
    ("Разместите пост в ВК.", True),
    ("Сделайте пост в ВК.", True),
    ("Опубликуйте пост без скидки в ВК.", True),
    ("Опубликуйте пост в Telegram без скидки.", False),
    ("Опубликуйте в Telegram пост о переходе из ВК.", False),
    ("Не делайте публикацию в ВК.", False),
    ("Подготовьте анонс для ВКонтакте.", True),
    ("В Телеграме и ВК разместите пост.", True),
    ("Разместите анонс в ТГ,\nВКонтакте и на витрине.", True),
    ("Разместите в ТГ пост о ВК.", False),
    ("Разместите пост о ВК в Telegram.", False),
    ("Опубликуйте в Telegram историю о запуске в ВК.", False),
    ("Вместо ВК используйте Telegram.", False),
    ("Разместите в ТГ, но не в ВК.", False),
    ("Разместите не в ТГ, а в ВК.", True),
    ("Разместите без ВК в Telegram.", False),
    ("Опубликуйте в ТГ, а завтра в ВК.", True),
    ("Publish on Telegram about moving from VK.", False),
    ("Publish without a coupon on VK.", True),
    ("Do not post on VK. Post on Telegram.", False),
    ("Post on Telegram instead of VK.", False),
    ("Post on VK instead of Telegram.", True),
    ("Post on Telegram, not on VK.", False),
    ("Post on Telegram, also on VK.", True),
    ("Publish on Telegram a comparison of VK and YouTube.", False),
    ("On VK, publish the announcement.", True),
    ("Опубликуйте пост в ВК и не упоминайте Telegram.", True),
    ("Не публикуйте в Telegram, разместите в ВК.", True),
    ("В ВК не публикуйте, а в ТГ разместите.", False),
    ("Опубликуйте в ВК текст «только Telegram».", True),
    ("Не советую публиковать пост в ВК.", False),
    ("Опубликуйте пост со словами «переходим в ВК» в Telegram.", False),
    ("Сравните ВК и Telegram.", False),
    ("Сделайте сравнение ВК и Telegram.", False),
    ("Опубликуйте в Telegram, кроме ВК и Instagram.", False),
    ("В Telegram опубликуйте пост и продублируйте в ВК.", True),
    ("Опубликуйте в ВК не сегодня, а завтра.", True),
    ("Опубликуйте в ТГ, ВК, а в Instagram не публикуйте.", True),
    ("Do not publish the post on VK.", False),
    ("Опубликуйте историю о скидке в ВК.", True),
    ("Опубликуйте пост о запуске продукта в ВК.", True),
    ("В ВК и в Telegram опубликуйте пост.", True),
    ("В ВК, в Telegram разместите пост.", True),
    ("Сделайте два поста в ВК.", True),
    ("Не рекомендуем публиковать в ВК.", False),
    ("Не публикуйте в Telegram, а в ВК.", True),
    ("Не публикуйте в ВК, а в Telegram.", False),
    ("Предложение без скидки. Выложите его на Facebook.", True),
]


@pytest.mark.parametrize("text,blocked", CASES, ids=[f"C{i:02}" for i in range(1, len(CASES)+1)])
def test_mentor_channel_gate(text, blocked):
    assert outside_channels(text, SCOPE) is blocked
    service, operation = _service("Что делать?", text, channels=SCOPE)
    if blocked:
        with pytest.raises(MentorAnswerRejected):
            asyncio.run(operation)
        assert service._finish_question.await_args.kwargs["rejected"]
    else:
        assert asyncio.run(operation).paragraphs == [text]
    # The independent quantitative gate gets its one existing repair
    # before the channel gate if the copy spells out a count.
    expected = 2 if "два поста" in text else 1
    assert service.model_call.await_count == expected


@pytest.mark.parametrize("question,allowed", [
    ("Now use only VK and Telegram.", True),
    ("Only VK?", False),
    ("Только VK и Telegram.", True),
    ("Теперь только VK, Telegram и неизвестная сеть.", False),
    ("Мы использовали только VK.", False),
    ("Раньше писали так. «Только VK.»", False),
    ("Только ВК. Только ТГ.", False),
    ("Только ВК или ТГ?", False),
    ("Цитата «План. Только VK. Дальше».", False),
    ("Channels: only VK.", True),
])
def test_owner_override(question, allowed):
    scope = current_channel_scope(dict(channel_scope=SCOPE, dialogue=[], current_question=question))
    assert outside_channels("Разместите анонс в VK.", scope) is not allowed


@pytest.mark.parametrize("first,second,blocked", [
    ("Опубликуйте анонс:", "в Telegram и ВК.", True),
    ("Разместите пост", "в ВК и в Telegram.", True),
    ("Разместите пост в ТГ.", "В ВК раньше был отклик.", False),
])
def test_split_recommendation(first, second, blocked):
    service, operation = _service("Что делать?", "", channels=SCOPE)
    service.model_call.return_value = json.dumps({
        "focus": "alternative", "blocks": [{"text": t, "evidence_id": None} for t in (first, second)],
        "actions": _mock_declarations(first, second),
    })
    if blocked:
        with pytest.raises(MentorAnswerRejected):
            asyncio.run(operation)
    else:
        assert asyncio.run(operation).paragraphs == [first, second]
