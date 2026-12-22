"""Handwritten claims independent of the deterministic channel parser."""
import pytest

from tests.test_w113_actions import action, check


TG = action("telegram")
TOPIC = action("telegram", topics=["vk"])
FROM_VK = action("telegram", kind="copy", sources=["vk"])

# Each row goes through both internal generation formats.
CASES = [
    (["Опубликуйте в Telegram памятку по работе с группами ВК."], [TOPIC], False),
    (["Отправьте анонс в группу ВК."], [], True),
    (["ВКонтакте тоже стоит выложить анонс."], [], True),
    (["ВКонтакте не стоит выкладывать анонс."], [], False),
    (["ВКонтакте не следует отправлять анонс."], [], False),
    (["ВКонтакте тоже стоит выложить анонс, как в Telegram."], [TOPIC], True),
    (["Отправьте анонс в группу ВК и в Telegram."], [TOPIC], True),
    (["Отправьте в группу Telegram памятку по работе с группами ВК."], [TOPIC], False),
    (["В Telegram опубликуйте памятку по работе с группами ВК, а в ВК — копию."], [TOPIC], True),
    (["Опубликуйте в Telegram памятку по работе с клиентами и в ВК."], [TOPIC], True),
    (["В группу ВК отправьте анонс."], [], True),
    (["В группе VK стоит опубликовать пост."], [], True),
    (["Памятка по работе с группами ВК пригодится для Telegram."], [], False),
    (["Не отправляйте анонс в группу ВК."], [], False),
    (["Отправьте анонс в Telegram."], [], True),
    (["Отправьте анонс в Telegram."], [TG], False),
    (["Отправьте анонс в Telegram.", "ВКонтакте тоже стоит выложить анонс."], [TG], True),
    (["Отправьте анонс", "в Telegram."], [], True),
    (["Отправьте анонс в Telegram.", "В Telegram другая аудитория."],
     [action("telegram", index=1)], True),
    (["Отправьте анонс в Telegram. Опубликуйте в Telegram и пост."], [TG], True),
    (["Отправьте анонс в Telegram. Опубликуйте в Telegram и пост."], [TG, TG], False),
    (["Скопируйте пост из группы ВК в Telegram."], [FROM_VK], False),
    (["Скопируйте пост из группы ВК в Telegram."], [action("telegram", kind="copy")], True),
    (["Скопируйте пост из ВК в Telegram."], [TOPIC], True),
    (["Скопируйте пост из ВК в Telegram. Из YouTube перенесите ролик в Telegram."],
     [FROM_VK, action("telegram", kind="move", sources=["youtube"])], False),
    (["Send the announcement to the VK group."], [], True),
    (["Do not send the announcement to the VK group."], [], False),
    (["Отправьте анонс в Telegram, а также в группу ВК."], [TG], True),
    (["Сделайте кросспостинг из ВК в Telegram."], [action("telegram", kind="crosspost")], True),
    (["Сделайте кросспостинг из ВК в Telegram."],
     [action("telegram", kind="crosspost", sources=["vk"])], False),
    (["В Telegram опубликуйте инструкцию по настройке сообществ ВК."], [TOPIC], False),
    (["Перекиньте пост из ВК в Telegram."], [action("telegram", kind="move")], True),
    (["Перекиньте пост из ВК в Telegram."], [action("telegram", kind="move", sources=["vk"])], False),
    (["Опубликуйте в Telegram пост о переходе из ВК."], [TOPIC], False),
    (["В Telegram опубликуйте инструкцию по настройке сообщества ВКонтакте."], [TOPIC], False),
    (["Загрузите афишу в сообщество ВК."], [], True),
    (["В группу ВК анонс отправлять не нужно."], [], False),
    (["В группу ВК анонс отправлять не нужно, а в Telegram отправьте."], [TG], False),
    (["В группу Telegram анонс отправлять не нужно, а в ВК отправьте."], [], True),
    (["В ВК не публикуйте, а в ТГ разместите."], [TG], False),
    (["Опубликуйте пост из ВК в Telegram."], [FROM_VK], False),
    (["Опубликуйте пост из ВК в Telegram."], [action("telegram", kind="copy")], True),
    (["Опубликуйте пост из ВК в Telegram."], [TOPIC], True),
    (["Опубликуйте в Telegram пост о сравнении с ВК."], [TOPIC], False),
    (["Перекиньте пост из Telegram в ВК."], [], True),
    (["Сделайте перепост в ВК."], [], True),
    (["Вам стоит сделать репост в ВК."], [], True),
    (["В нашу группу ВК отправьте анонс."], [], True),
    (["В ВК анонс публиковать пока не стоит."], [], False),
    (["Перекиньте пост из нашей группы ВК в Telegram."], [FROM_VK], False),
    (["Сделайте перепост из Telegram в свою группу ВК."], [TOPIC], True),
    (["В ваше сообщество ВК анонс отправлять сейчас не нужно."], [], False),
    (["На своей странице ВК опубликуйте анонс."], [], True),
    (["Вам не стоит делать репост в ВК."], [], False),
    (["Вам стоит делать репост в ВК."], [], True),
]


@pytest.mark.parametrize("structured", [False, True])
@pytest.mark.parametrize("blocks,actions,blocked", CASES, ids=[f"A{i:02}" for i in range(1, len(CASES) + 1)])
def test_channel_roles(blocks, actions, blocked, structured):
    check(blocks, actions, blocked, structured=structured)

