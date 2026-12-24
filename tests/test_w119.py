"""An owner decision applies atomically to the whole turn in both consumers."""
import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from app.channel_preferences import allowed_channels, channel_names, owner_channel_update, resolve_channel_history
from app.services.facts_extractor import extract_facts


@pytest.mark.parametrize("before,question,after", [
    ("Telegram", "ВКонтакте — единственный канал.", "VK"),
    ("Telegram", "Переходим с Telegram на ВК.", "VK"),
    ("YouTube", "С YouTube переходим на ВКонтакте.", "VK"),
    ("Instagram", "С Инстаграма мы перейдём на YouTube.", "YouTube"),
    ("Telegram", "В соседнем регионе магазин работает только в ВК.", "Telegram"),
    ("VK", "Другие студии используют только Instagram.", "VK"),
    ("VK", "С ВК переходим на Telegram?", "VK"),
    ("VK", "Перейдём с ВК на ВК.", ""),
    ("VK", "Работаем только в VK или Telegram.", ""),
    ("VK", "Только Telegram или.", ""),
    ("Telegram", "К Telegram добавьте ВК или YouTube.", ""),
    ("Telegram и VK", "Исключите Telegram или ВК.", ""),
    ("Telegram и VK", "Мы больше не работаем в Telegram.", "VK"),
    ("Telegram", "Не публикуем в Telegram.", ""),
    ("Telegram и VK", "Больше не публикуйте в Telegram.", "VK"),
    ("Telegram и VK", "Запрещаю использовать Telegram, например, в акциях.", "VK"),
    ("Telegram и VK", "Не используйте Telegram, даже если попрошу.", "VK"),
    ("Telegram и VK", "Исключите Telegram, как у коллег.", "VK"),
    ("Telegram", "Не используйте Telegram при продвижении.", ""),
    ("Telegram", "Теперь Telegram больше не разрешён.", ""),
    ("Telegram", "Отменяем все разрешения.", ""),
    ("Telegram и VK", "Ни Telegram, ни ВК не подходят.", ""),
    ("Telegram", "Закрываем Telegram.", ""),
    ("Telegram", "Не надо больше Telegram.", ""),
    ("Telegram", "Только ВК, если будет бюджет.", "Telegram"),
    ("Telegram", "Переходим на ВК, как у коллег.", "VK"),
    ("Telegram", "Работаем только в ВК, как у конкурента.", "VK"),
    ("Telegram", "Работаем только в ВК, как в примере, если будет бюджет.", "Telegram"),
    ("Telegram", "По-прежнему только Telegram. Команда предлагает работать в ВК.", "Telegram"),
    ("Telegram", "Как и раньше, только Telegram.", "Telegram"),
    ("Telegram", "У конкурента запретили Telegram, а мы оставляем только ВК.", "VK"),
    ("Telegram", "Уберите Telegram из списка.", ""),
    ("Telegram", "Давайте без Telegram.", ""),
    ("Telegram", "Пока без Telegram.", ""),
    ("Telegram", "Запрещаю использовать Telegram, как у конкурента.", ""),
    ("Telegram", "Вместо Telegram теперь ВК.", "VK"),
    ("Telegram", "Вместо Telegram будем использовать ВК.", "VK"),
    ("Telegram", "Вместо Telegram используем ВК.", "VK"),
    ("Telegram", "Будем использовать ВК вместо Telegram.", "VK"),
    ("Telegram", "Теперь ВК вместо Telegram.", "VK"),
    ("Telegram", "Вместо Telegram будем работать во ВКонтакте.", "VK"),
    ("VK", "Вместо ВК будем использовать Telegram.", "Telegram"),
    ("VK", "Теперь Telegram вместо ВКонтакте.", "Telegram"),
    ("Telegram", "Не будем использовать ВК вместо Telegram.", "Telegram"),
    ("Telegram", "Вместо Telegram не будем использовать ВК.", "Telegram"),
    ("Telegram", "Мы не будем использовать ВК вместо Telegram.", "Telegram"),
    ("Telegram", "А если будем использовать ВК вместо Telegram?", "Telegram"),
    ("Telegram", "Клиент сказал «Теперь ВК вместо Telegram».", "Telegram"),
    ("Telegram", "Не исключайте Telegram.", "Telegram"),
    ("YouTube", "Из YouTube переходим в Telegram.", "Telegram"),
    ("YouTube", "Разрешаю одновременно и VK, и Facebook.", "YouTube VK Facebook"),
    ("Telegram", "Без ВК. Telegram не исключаем.", "Telegram"),
    ("Telegram", "Только ВКонтакте. Но ВКонтакте нельзя.", ""),
    ("Telegram", "А если перейти только на ВК?", "Telegram"),
    ("Telegram и YouTube", "Работать будем только в ВК.", "VK"),
    ("Telegram", "ВК — единственный канал, Telegram исключаем.", "VK"),
    ("Telegram", "Теперь оба канала: Телеграм и ВК.", "Telegram VK"),
    ("YouTube", "Разрешаю ещё и Telegram.", "YouTube Telegram"),
    ("VK", "Используем ВК и YouTube, больше ничего.", "VK YouTube"),
    ("VK", "В дополнение к ВК подключаем YouTube.", "VK YouTube"),
    ("Telegram и VK", "Добавьте к ним ещё Ютуб.", "Telegram VK YouTube"),
    ("Telegram", "Только ТГ. И одновременно только ВК.", ""),
    ("VK", "Работать будем только в ТГ.", "Telegram"),
    ("Telegram и YouTube", "Использовать будем исключительно рассылку.", "рассылка"),
    ("Instagram", "Продвигаться будем только в Telegram.", "Telegram"),
    ("рассылка", "Instagram — единственная площадка для продвижения.", "Instagram"),
    ("Instagram", "Разрешаю также ВКонтакте.", "Instagram VK"),
    ("YouTube", "Теперь оба канала — YouTube и рассылка.", "YouTube рассылка"),
    ("Telegram", "Только YouTube и одновременно только VK.", ""),
    ("YouTube", "Исключительно Instagram, при этом Instagram под запретом.", ""),
    ("VK и Telegram", "Уберите ВК и добавьте YouTube.", "Telegram YouTube"),
    ("Telegram", "Добавь ВК. ВК запрещён.", ""),
    ("Telegram", "ВК и ТГ — единственная площадка.", ""),
    ("Telegram", "Замените Telegram на YouTube.", "YouTube"),
    ("VK и Telegram", "Telegram использовать больше не будем.", "VK"),
    ("Telegram", "Если будет сезон, переходим с Telegram на ВК.", "Telegram"),
    ("Telegram", "У конкурента ВК — единственный канал.", "Telegram"),
    ("Telegram", "Сравни Telegram и ВК, но только в ВК?", "Telegram"),
    ("Telegram", "Раньше работали в Telegram, теперь только ВК.", "VK"),
    ("Telegram", "Пример: «Только ВК». Telegram запрещён.", ""),
    ("Telegram", "Отменяем все каналы.", ""),
    ("Telegram", "Только ВК или YouTube, ещё не решили.", ""),
])
def test_owner_decision(before, question, after):
    scope = resolve_channel_history(f"Только {before}.", [question])
    assert scope and allowed_channels(scope) == channel_names(after)
    previous = before.split(" и ")
    updated = owner_channel_update(previous, question)
    assert channel_names(" ".join(previous if updated is None else updated)) == channel_names(after)


def test_model_cannot_overwrite_owner_permissions(monkeypatch):
    model = AsyncMock(return_value=(json.dumps({"facts": {"channels": ["ВК"]}}), {}))
    monkeypatch.setattr("app.services.facts_extractor.openai_chat", model)
    result = asyncio.run(extract_facts({"channels": ["Telegram"]}, "У конкурента канал ВК."))
    assert result["facts"]["channels"] == ["Telegram"]
def test_temporary_product_and_audience_withdrawal(monkeypatch):
    from app.services.brand_profile_service import BrandProfileService

    profile = {"product_description": "Молоко", "pricing": "100 ₽ за литр", "offer": "литр в подарок",
               "audience": "семьи"}
    model = AsyncMock()
    monkeypatch.setattr("app.services.facts_extractor.openai_chat", model)
    state = {}
    for message, delta in [
        ("Меняем продукт. Теперь продукт — Ремонт.", {"product_description": "Ремонт"}),
        ("Отменяю аудиторию семьи.", {"audience": "семьи"}),
        ("Что теперь?", {}),
        ("Наша аудитория — мастера.", {"audience": "мастера"}),
    ]:
        model.return_value = (json.dumps({"facts": delta}), {})
        state = asyncio.run(extract_facts(state, message))["facts"]
        view = BrandProfileService.merge_context(profile, state)
        assert not view.get("pricing") and not view.get("offer")
        assert "withdrawn_fields" not in view
        if message == "Что теперь?":
            assert not view.get("audience")
    assert view["audience"] == "мастера"
    assert profile["pricing"] == "100 ₽ за литр" and profile["audience"] == "семьи"


def test_rejected_platform_never_reaches_image_generation():
    from app.services.chat_image_service import ChatImageService

    generator = AsyncMock()
    service = ChatImageService(generator)
    assert asyncio.run(service.generate_if_requested(
        "Без ВК. Сделай картинку.", "owner", "key", {"channels": ["Telegram"]},
    )) is None
    generator.generate.assert_not_called()


def test_publication_veto_after_qc(monkeypatch):
    from tests.test_chat_service import build_service
    from types import SimpleNamespace

    monkeypatch.setattr("app.services.chat_service.scope_guard", AsyncMock(return_value=(True, None)))
    service, _, response, *_ = build_service(context_result=SimpleNamespace(
        summary="", facts_json={"channels": ["Telegram"]},
    ))
    response.generate = AsyncMock(return_value={
        "reply": "Проверьте спрос.", "actions": [{"type": "suggestion", "text": "ВК: разместите пост."}],
    })
    result = asyncio.run(service.handle("user-1", "Как это сделать?"))
    assert not result["actions"] and "канал" in result["reply"]
