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


@pytest.mark.parametrize("text,claims,blocked", [
    ("В группе ВК принимайте заказы на букеты.", [action("vk", kind="promote")], False),
    ("Соберите в ВК отзывы о качестве.", [], False),
    ("Пригласите слушателей через канал YouTube.", [], True),
    ("Не привлекайте клиентов через YouTube, в ВК собирайте заявки.", [action("vk")], False),
    ("Откажитесь от плана разместить рекламу в ВК, но пригласите зрителей через YouTube.", [], True),
    ("Сообщите в ВК об акции и собирайте заявки в ВК.", [action("vk")], True),
    ("В ВК опубликуйте памятку по продаже и на YouTube.", [action("vk", topics=["youtube"])], True),
    ("Разместите в ВК статью о Telegram. Выложите в ВК обзор YouTube.",
     [action("vk", topics=["youtube"]), action("vk", topics=["telegram"])], False),
    ("В ВК опубликуйте статью о Telegram. Выложите в ВК обзор YouTube.",
     [action("vk", topics=["youtube"]), action("vk", topics=["youtube"])], True),
    ("Опубликуйте в ВК афишу.", [action("vk", topics=["vk"])], True),
    ("Перешлите в ВК отзыв из Telegram. Скопируйте из Telegram в ВК анонс.",
     [action("vk", kind="copy", sources=["telegram"]), action("vk", kind="move", sources=["telegram"])], False),
])
def test_local_roles(text, claims, blocked):
    check([text], claims, blocked, channels="Только ВК.")


@pytest.mark.parametrize("scope,question,blocked", [
    ("Только ВК и YouTube.", "Без ВК.", True),
    ("Только Telegram.", "Без YouTube.", True),
    ("Без Telegram.", "ВК запрещён.", True),
    ("Только Telegram.", "Теперь только ВК. Без YouTube.", False),
    (None, "Не используйте YouTube.", False),
    (None, "Запрещённый канал: ВК.", True),
    ("Только ВК.", "ВК запрещён?", False),
    ("Только ВК.", "Ранее предлагали «Без ВК».", False),
])
def test_scope_changes(scope, question, blocked):
    check(["Соберите заявки через сообщество ВК."], [action("vk", kind="promote")], blocked,
          channels=scope, question=question)


def test_persisted_exclusions_are_additive_until_replacement():
    import asyncio
    from unittest.mock import AsyncMock

    from app.marketing_copilot.channel_scope import outside_channels
    from app.marketing_copilot.mentor import CaseMentorService

    session = AsyncMock()
    rows = session.stream_scalars.return_value
    rows.__aiter__.return_value = ["Что дальше?"] * 15 + [
        "Без Telegram.", "ВК запрещён.", "Теперь только ВК, Telegram и YouTube.", "Без YouTube.",
    ]
    scope = asyncio.run(CaseMentorService(None, None)._earlier_channel_scope(session, "run", None, "Только Telegram."))
    assert not outside_channels("Опубликуйте на YouTube.", scope)
    for name in ("Telegram", "ВК", "Instagram"):
        assert outside_channels(f"Опубликуйте в {name}.", scope)
    rows.close.assert_awaited_once()


@pytest.mark.parametrize("text,claims,blocked", [
    ("Настройте рекламу в ВК.", [], True),
    ("Набирайте клиентов в группе ВК.", [], True),
    ("Приведите клиентов через группу ВК.", [], True),
    ("Соберите статистику по заявкам в ВК.", [], False),
    ("Соберите данные о клиентах ВК.", [], False),
    ("В Telegram расскажите, как привлечь клиентов через ВК.", TG_TOPIC, False),
])
def test_review_predicate_objects(text, claims, blocked):
    check([text], claims, blocked)


@pytest.mark.parametrize("question", [
    "Только Telegram, без ВК.", "Запрещено использовать ВК.", "Запрещаю использовать ВК.",
    "Исключите ВК из плана.", "ВК исключите.",
])
def test_review_bans(question):
    check(["Пригласите покупателей через ВК."], [action("vk")], True, channels=None, question=question)


@pytest.mark.parametrize("text,blocked", [
    ("Сбор заявок — через группу ВК.", True),
    ("Привлекайте новых клиентов из ВК.", True),
    ("Направьте клиентов в сообщество ВК.", True),
    ("Рекомендуем вести группу ВК.", True),
    ("Оставьте ссылку на регистрацию в ВК.", True),
    ("Пригласить людей через ВК не нужно.", False),
])
def test_acquisition_and_local_negation(text, blocked):
    check([text], [], blocked)


@pytest.mark.parametrize("question", ["Только ВК, без рекламы?", "Только ВК, без Telegram?"])
def test_compound_question_cannot_replace_owner_choice(question):
    check(["Разместите пост в ВК."], [action("vk")], True, question=question)


@pytest.mark.parametrize("text,claims,blocked", [
    ("Создайте форму для сбора заявок в ВК.", [], True),
    ("Запишите клиентов через ВК.", [], True),
    ("Пригласите клиентов через «группу ВК».", [], True),
    ("Настройте таргетинг в ВК.", [], True),
    ("В Telegram опубликуйте инструкцию по настройке рекламы в сообществе ВК.", TG_TOPIC, False),
    ("Опубликуйте в Telegram инструкцию, как правильно собирать заявки через ВК.", TG_TOPIC, False),
    ("Опубликуйте в Telegram инструкцию, как собирать заявки и привлекать клиентов через ВК.", TG_TOPIC, False),
    ("Опубликуйте в Telegram инструкцию, как собирать заявки, затем пригласите клиентов через ВК.", TG_TOPIC, True),
])
def test_review_nested_actions(text, claims, blocked):
    check([text], claims, blocked)


@pytest.mark.parametrize("text,claims,blocked", [
    ("В Telegram публикуйте новости. ВК — сбор заявок.", TG_TOPIC, True),
    ("Не стоит публиковать анонс и собирать заявки в группе ВК.", [], False),
    ("Раньше мы советовали приглашать клиентов в ВК.", [], False),
    ("Не стоит публиковать пост в ВК и пригласите клиентов через ВК.", [], True),
])
def test_review_nominal_campaign_and_polarity(text, claims, blocked):
    check([text], claims, blocked)


@pytest.mark.parametrize("text,blocked", [
    ("ВК: соберите заявки на дегустацию.", True),
    ("ВК — пригласите клиентов на дегустацию.", True),
    ("Для сбора заявок выберите ВК.", True),
    ("Канал для сбора заявок — ВК. Соберите там заявки.", True),
    ("Для сбора заявок — ВК.", True),
    ("Канал для сбора заявок — ВК. Не собирайте там заявки.", False),
    ("ВК — источник данных. Сравните с Telegram.", False),
    ("ВК: не приглашайте клиентов.", False),
    ("Рекомендуем ВК для сбора заявок.", True),
    ("Не рекомендуем ВК для сбора заявок.", False),
    ("Дайте ссылку на запись в ВК.", True),
    ("Не давайте ссылку на запись в ВК.", False),
])
def test_channel_headings(text, blocked):
    check([text], [], blocked)
