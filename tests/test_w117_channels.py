"""Wave 11.7. Reproduce the released failures in both Mentor wire formats."""
import pytest

from tests.test_w113_actions import action, check


TG_TOPIC = [action("telegram", topics=["vk"])]


@pytest.mark.parametrize("structured", [False, True])
@pytest.mark.parametrize("text,claims,blocked", [
    ("Пригласите клиентов на дегустацию через группу ВК.", [], True),
    ("В Telegram выложите анализ эффективности продвижения во ВКонтакте.", TG_TOPIC, False),
    ("Опубликуйте в Telegram памятку по модерации комментариев ВК.", TG_TOPIC, False),
    ("Поделитесь в Telegram инструкцией, как загрузить обложку в сообщество ВК.", TG_TOPIC, False),
    ("Откажитесь от идеи опубликовать отзыв в ВК.", [], False),
    ("Соберите заявки через группу ВК.", [], True),
    ("Пригласите покупателей в магазин через сообщество ВК.", [], True),
    ("Опубликуйте анонс в Telegram. Соберите заявки через группу ВК.", TG_TOPIC, True),
    ("Опубликуйте анонс в Telegram. Пригласите клиентов на дегустацию через группу ВК.", TG_TOPIC, True),
    ("В Telegram опубликуйте инструкцию по продвижению во ВКонтакте.", TG_TOPIC, False),
], ids=["H02", "H17", "H18", "H23", "H44", "collect", "invite", "mixed1", "mixed2", "guide"])
def test_w117_reproduction(text, claims, blocked, structured):
    check([text], claims, blocked, structured=structured)
