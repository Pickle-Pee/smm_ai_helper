"""A change in owner permission must survive the public Mentor boundary."""
import asyncio
import json

import pytest

from app.marketing_copilot.channel_scope import current_channel_scope, valid_publications
from app.marketing_copilot.mentor_contracts import PublicationAction
from tests.test_mentor_strategy_limits import _service
from tests.test_w113_actions import action, check, wire


REPLACE = [
    "Теперь только ВК, Telegram исключаем.",
    "Работаем только во ВКонтакте.",
    "Теперь работаем исключительно в ВК.",
    "Теперь используем только ВК.",
    "Теперь только ВК.",
]
REVOKE = [
    "Больше не используем Telegram.", "Telegram больше не используем.",
    "Только Telegram. Без Telegram.", "Только ВК. Только Telegram.",
]


def allowed(scope):
    return {key for key, name in [("telegram", "Telegram"), ("vk", "ВК"), ("youtube", "YouTube")]
            if valid_publications([f"Разместите пост в {name}."], [PublicationAction(**action(key))], scope)}


@pytest.mark.parametrize("question", REPLACE + REVOKE)
def test_current_and_valid(question):
    scope = current_channel_scope(dict(channel_scope="Только Telegram.", dialogue=[], current_question=question))
    assert allowed(scope) == ({"vk"} if question in REPLACE else set())


@pytest.mark.parametrize("structured", [False, True])
@pytest.mark.parametrize("question", REPLACE)
@pytest.mark.parametrize("key,place", [("telegram", "Telegram"), ("vk", "ВК")])
def test_owner_replaces(question, key, place, structured):
    check([f"Разместите пост в {place}."], [action(key)], key != "vk", structured=structured, question=question)


@pytest.mark.parametrize("structured", [False, True])
@pytest.mark.parametrize("question", REVOKE)
def test_empty_is_a_saved_clarification(question, structured):
    service, operation = _service(question, "", channels="Только Telegram.")
    service.structured_grounding = structured
    service.model_call.return_value = json.dumps(wire(["Разместите пост в Telegram."], [action("telegram")],
                                                      structured=structured))
    answer = asyncio.run(operation)
    assert "канал" in answer.paragraphs[0] and "?" in answer.paragraphs[0]
    assert service._finish_question.await_args.args[-1] == answer
    service.model_call.assert_not_called()


@pytest.mark.parametrize("structured", [False, True])
@pytest.mark.parametrize("text,scope,claims", [
    ("Что помешало вам в прошлый раз собрать заявки в Telegram?", "Только ВК.", []),
    ("На YouTube разместите видеоурок по настройке уведомлений в Telegram.", "Только YouTube.",
     [action("youtube", topics=["telegram"])]),
    ("Разместите в ВК обзор отличий местных клипов от коротких видео на YouTube.", "Только Telegram и ВКонтакте.",
     [action("vk", topics=["youtube"])]),
], ids=["Q035", "Q045", "Q067"])
def test_w117_false_positives(text, scope, claims, structured):
    check([text], claims, False, structured=structured, channels=scope)


@pytest.mark.parametrize("text", [
    "Что помешало вам в прошлый раз собрать заявки? Соберите заявки в ВК.",
    "В Telegram разместите урок по настройке профиля и в ВК.",
    "Опубликуйте в Telegram обзор отличий от конкурентов, а также в ВК.",
    "Что помешало вам в прошлый раз? Попробуйте собрать заявки в ВК.",
])
def test_new_action_is_still_checked(text):
    check([text], [action("telegram", topics=["vk"])] if "Telegram" in text else [], True)


def test_dialogue_updates_only_from_owner():
    packet = dict(channel_scope="Только Telegram.", dialogue=[])
    for question, expected in [
        ("Работаем только во ВКонтакте.", {"vk"}),
        ("А если только Telegram?", {"vk"}),
        ("Теперь используем оба канала.", {"vk", "telegram"}),
        ("Telegram больше не используем.", {"vk"}),
        ("Добавьте YouTube.", {"vk", "youtube"}),
        ("Например, «Только Telegram».", {"vk", "youtube"}),
        ("Без ВК и YouTube.", set()),
        ("Что теперь?", set()),
        ("Теперь только Telegram.", {"telegram"}),
    ]:
        packet["current_question"] = question
        assert allowed(current_channel_scope(packet)) == expected
        packet["dialogue"].append(dict(user=question, assistant="Только YouTube."))


@pytest.mark.parametrize("conditional", ["Если сократится бюджет", "Например", "Предположим"])
def test_conditional_exclusion_does_not_change_permissions(conditional):
    scope = current_channel_scope(dict(channel_scope="Только Telegram.", dialogue=[],
                                       current_question=f"{conditional}, Telegram исключаем."))
    assert allowed(scope) == {"telegram"}


@pytest.mark.parametrize("text,expected", [
    ("Мы теперь работаем только в ВК.", {"vk"}),
    ("Единственная площадка — Telegram, ВК.", set()),
    ("Единственный канал — ВК и YouTube.", set()),
    ("Мы больше не будем использовать Telegram.", set()),
    ("Впредь не используем Telegram.", set()),
    ("Telegram мы больше не используем.", set()),
    ("Мы теперь работаем только в ВК?", {"telegram"}),
    ("Только ВК, YouTube, Telegram исключаем.", {"vk", "youtube"}),
    ("Telegram больше не будем использовать.", set()),
    ("Будем публиковать только в YouTube.", {"youtube"}),
    ("Мы будем работать исключительно во ВКонтакте.", {"vk"}),
    ("Теперь единственный канал — YouTube.", {"youtube"}),
    ("Наш канал — только ВК.", {"vk"}),
    ("Telegram исключаем, теперь только YouTube.", {"youtube"}),
    ("Не используем Telegram, а работаем только в ВК.", {"vk"}),
    ("Только YouTube, но YouTube под запретом.", set()),
    ("Только ВК, а теперь только YouTube.", set()),
    ("Добавим ещё и YouTube.", {"telegram", "youtube"}),
    ("Включите также ВК.", {"telegram", "vk"}),
    ("К Telegram добавьте ВКонтакте.", {"telegram", "vk"}),
    ("К ВК добавьте YouTube.", set()),
    ("Если будем работать только в ВК, Telegram исключаем.", {"telegram"}),
    ("Telegram исключаем, теперь только YouTube?", {"telegram"}),
    ("Например, единственный канал — ВК.", {"telegram"}),
    ("К Telegram добавьте YouTube?", {"telegram"}),
    ("Будем работать только в ВК и новой сети.", set()),  # Unknown destination requires clarification.
])
def test_owner_clause_semantics(text, expected):
    from app.marketing_copilot.channel_scope import owner_channel_update, channel_names

    scope = current_channel_scope(dict(channel_scope="Только Telegram.", dialogue=[], current_question=text))
    assert allowed(scope) == expected
    change = owner_channel_update(["Telegram"], text)
    actual = ["Telegram"] if change is None else change
    assert channel_names(" ".join(actual)) == expected
