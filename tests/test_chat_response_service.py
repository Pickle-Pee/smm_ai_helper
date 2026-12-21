import asyncio
import json
from unittest.mock import AsyncMock

import pytest

import app.services.assistant_core as assistant_core
import app.services.chat_response_service as chat_response_module
from app.services.chat_response_service import ChatResponseService


class FakeLogger:
    def __init__(self):
        self.exceptions = []

    def error(self, message, *args):
        self.exceptions.append(message % args)


@pytest.mark.parametrize("message,reply", [
    ("Объясни UTM одним предложением.", "UTM-метки помогают определить источник перехода."),
    ("Дай ровно три пункта.", "- Разметить ссылку.\n- Проверить переход.\n- Сравнить отчёты."),
    ("Дай один конкретный совет.", "Поставьте ссылку на предзаказ в закреплённое сообщение."),
    ("Кратко, без пояснений.", "Начните с текущих клиентов."),
    ("Ответь до 5 слов.", "Проверяйте источник каждого заказа."),
    ("Только таблица.", "Канал | Метрика\nTelegram | Предзаказы"),
    ("Ответь только таблицей.", "Канал | Метрика | Период\nTelegram | Предзаказы | Неделя"),
    ("Ответь только таблицей из двух столбцов.", "Канал | Метрика\nTelegram | Предзаказы"),
    ("Ответь только таблицей с одной строкой данных и двумя столбцами.", "Канал | Метрика\n--- | ---\nTelegram | Предзаказы"),
    ("Только список.", "- Проверить переходы.\n- Сверить заказы."),
    ("Дай краткое резюме сохранённой стратегии.", "Сначала закрепить ссылку, затем измерить предзаказы."),
    ("Назови один приоритет.", "Сократите путь до предзаказа для своих подписчиков."),
    ("Теперь смени формат по той же задаче: один совет одним предложением до 12 слов.",
     "Начните с предзаказов в Telegram среди текущих подписчиков."),
    ("Дай одно действие и ровно три коротких пункта.",
     "Закрепите ссылку на предзаказ.\n- Добавьте время.\n- Укажите вход.\n- Считайте заказы."),
    ("Now answer in one short sentence.", "Start with the existing Telegram audience."),
])
def test_explicit_format_uses_current_request_and_one_generation_without_extras(monkeypatch, message, reply):
    if "одно действие" in message:
        action, *points = reply.splitlines()
        model_reply = {"action": action, "points": [point.removeprefix("- ") for point in points]}
    elif message == "Ответь до 5 слов.":
        model_reply = {"words": reply.split()}
    else:
        model_reply = {"reply": reply}
    model = AsyncMock(return_value=(json.dumps(model_reply), {}))
    qc = AsyncMock()
    monkeypatch.setattr(assistant_core, "openai_chat", model)
    monkeypatch.setattr(chat_response_module, "qc_shorten", qc)
    history = [{"role": "user", "text": "Раньше дайте подробный анализ с пятью разделами."}]
    response = asyncio.run(ChatResponseService().generate(message, "Предыдущий анализ", {}, history))
    assert response == {"reply": reply, "actions": [], "follow_up_question": None}
    model.assert_awaited_once()
    qc.assert_not_called()
    call = model.call_args.kwargs
    if any(prompt in message for prompt in ("совет", "приоритет", "одно действие")):
        assert "State exactly one action the user can take" in call["messages"][0]["content"]
        assert "without a recommended action does not fulfill a request for advice" in call["messages"][0]["content"]
    assert call["response_format"]["schema"]["required"] == list(model_reply)
    if "points" in model_reply:
        points_schema = call["response_format"]["schema"]["properties"]["points"]
        assert points_schema["minItems"] == points_schema["maxItems"] == 3
    packet = json.loads(call["messages"][1]["content"].removeprefix("INPUT_JSON:\n"))
    assert packet["last_user_message"] == message and packet["last_messages"] == history
    assert packet["strategy_scaffold"] is None


def test_words_only_reply_uses_bounded_array_without_reformatting(monkeypatch):
    provider = AsyncMock(return_value=(json.dumps({"words": ["Считайте", "долю", "целевых", "заявок."]}), {}))
    monkeypatch.setattr(assistant_core, "openai_chat", provider)
    reply = asyncio.run(ChatResponseService().generate(
        "Сформулируй, как измерить качество заявок агентства. Ответь не более чем 12 словами.", "", {}, []
    ))
    assert reply == {"reply": "Считайте долю целевых заявок.", "actions": [], "follow_up_question": None}
    schema = provider.call_args.kwargs["response_format"]["schema"]
    assert schema["required"] == ["words"]
    assert schema["properties"]["words"] == {
        "type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 12,
    }
    provider.assert_awaited_once()


@pytest.mark.parametrize("text,accepted", [
    ("Явка волонтёров", True),
    ("Явка волонтёров: пришедшие ÷ записавшиеся × 100%.", False),
])
def test_metric_name_only_excludes_derivations_and_actions(monkeypatch, text, accepted):
    provider = AsyncMock(return_value=(json.dumps({"reply": text, "actions": [{"type": "suggestion", "text": "Other"}]}), {}))
    qc = AsyncMock(side_effect=AssertionError("Name-only reply cannot enter QC"))
    monkeypatch.setattr(assistant_core, "openai_chat", provider)
    monkeypatch.setattr(chat_response_module, "qc_shorten", qc)
    reply = asyncio.run(ChatResponseService().generate(
        "Назови одну метрику для учёта явки волонтёров. Ответь только названием метрики, без дополнительных пояснений.",
        "", {}, [],
    ))
    assert (reply["reply"] == text) is accepted
    assert reply["actions"] == [] and reply["follow_up_question"] is None
    assert "only the requested name" in provider.call_args.kwargs["messages"][0]["content"]
    qc.assert_not_awaited()
    provider.assert_awaited_once()


@pytest.mark.parametrize("message,reply", [
    ("Ответь до 2 слов.", "Здесь заведомо слишком много слов."),
    ("Ровно три пункта.", "- Первый.\n- Второй."),
    ("Только список.", "Вот ваши пункты:\n- Первый.\n- Второй."),
    ("Только таблица.", "Вот сравнение:\nКанал | Цель\nTelegram | Заказы"),
    ("Ответь только таблицей из двух столбцов.", "Канал | Цель | Период\nTelegram | Заказы | Неделя"),
    ("Ответь только таблицей из двух строк.", "Канал | Цель\nTelegram | Заказы\nVK | Переходы"),
    ("Ответь только таблицей с одной строкой данных.", "Канал | Цель\n--- | ---\nTelegram | Заказы\nVK | Переходы"),
    ("Ответь одним предложением.", "Вот первое. Вот второе."),
    ("Ответь не длиннее 3 слов.", "Здесь заведомо слишком много слов."),
    ("Ответь не более чем 3 словами.", "Здесь заведомо слишком много слов."),
    ("Ответь только маркированным списком без заголовка.", "Заголовок:\n- Начните с писем."),
    ("Ответь одним предложением без таблицы, списка, заголовка и пояснений.", "- Начните с писем."),
    ("Ответь одним предложением без таблицы, списка, заголовка и пояснений.", "# Напоминание\nОтправьте одно письмо."),
])
def test_mismatched_response_is_neither_truncated_nor_regenerated(monkeypatch, message, reply):
    raw = {"words": reply.split()} if "слов" in message else {"reply": reply}
    model = AsyncMock(return_value=(json.dumps(raw), {}))
    monkeypatch.setattr(assistant_core, "openai_chat", model)
    response = asyncio.run(ChatResponseService().generate(message, "", {}, []))
    assert response["reply"].startswith("Не удалось подготовить ответ в заданном формате.")
    assert response["actions"] == [] and response["follow_up_question"] is None
    model.assert_awaited_once()


def test_invalid_action_and_points_are_not_presented_as_a_valid_list(monkeypatch):
    model = AsyncMock(return_value=(json.dumps({"action": "Test the title", "points": ["Use UTM", "Count orders"]}), {}))
    monkeypatch.setattr(assistant_core, "openai_chat", model)
    response = asyncio.run(ChatResponseService().generate("Give one action and three short points", "", {}, []))
    assert response["reply"].startswith("Не удалось подготовить ответ в заданном формате.")
    model.assert_awaited_once()


def test_normalize_applies_policy_before_payload_normalization(monkeypatch):
    calls = []

    def fake_enforce_policy(payload):
        calls.append(("policy", payload))
        return {**payload, "policy": True}

    def fake_normalize(payload):
        calls.append(("normalize", payload))
        return {"reply": payload["reply"], "normalized": True}

    monkeypatch.setattr(chat_response_module, "enforce_policy", fake_enforce_policy)
    monkeypatch.setattr(chat_response_module, "normalize_assistant_payload", fake_normalize)

    result = ChatResponseService.normalize({"reply": "Blocked"})

    assert result == {"reply": "Blocked", "normalized": True}
    assert calls == [
        ("policy", {"reply": "Blocked"}),
        ("normalize", {"reply": "Blocked", "policy": True}),
    ]


def test_generate_runs_core_policy_qc_policy_and_normalize(monkeypatch):
    calls = []

    async def fake_generate_assistant_reply(**kwargs):
        calls.append(("generate", kwargs))
        return {"reply": "Raw"}

    def fake_enforce_policy(payload):
        calls.append(("policy", payload))
        return {**payload, "policy_passes": payload.get("policy_passes", 0) + 1}

    async def fake_qc_shorten(payload):
        calls.append(("qc", payload))
        return {**payload, "reply": "Short"}

    def fake_normalize(payload):
        calls.append(("normalize", payload))
        return {
            "reply": payload["reply"],
            "follow_up_question": None,
            "actions": [],
        }

    monkeypatch.setattr(
        chat_response_module,
        "generate_assistant_reply",
        fake_generate_assistant_reply,
    )
    monkeypatch.setattr(chat_response_module, "enforce_policy", fake_enforce_policy)
    monkeypatch.setattr(chat_response_module, "qc_shorten", fake_qc_shorten)
    monkeypatch.setattr(chat_response_module, "normalize_assistant_payload", fake_normalize)

    result = asyncio.run(
        ChatResponseService().generate(
            user_message="Сделай пост",
            summary="Summary",
            facts_json={"brand_name": "Brand"},
            last_messages=[{"role": "user", "text": "Сделай пост"}],
            url_summaries=[{"title": "Example"}],
        )
    )

    assert result == {
        "reply": "Short",
        "follow_up_question": None,
        "actions": [],
    }
    assert calls == [
        (
            "generate",
            {
                "user_message": "Сделай пост",
                "summary": "Summary",
                "facts_json": {"brand_name": "Brand"},
                "last_messages": [{"role": "user", "text": "Сделай пост"}],
                "url_summaries": [{"title": "Example"}],
            },
        ),
        ("policy", {"reply": "Raw"}),
        ("qc", {"reply": "Raw", "policy_passes": 1}),
        ("policy", {"reply": "Short", "policy_passes": 1}),
        (
            "normalize",
            {"reply": "Short", "policy_passes": 2},
        ),
    ]


def test_generate_falls_back_to_policy_result_when_qc_fails(monkeypatch):
    logger = FakeLogger()
    policy_calls = []

    async def fake_generate_assistant_reply(**_kwargs):
        return {"reply": "Raw"}

    def fake_enforce_policy(payload):
        policy_calls.append(payload)
        return {**payload, "safe": True}

    async def failing_qc_shorten(_payload):
        raise RuntimeError("QC unavailable")

    def fake_normalize(payload):
        return {
            "reply": payload["reply"],
            "safe": payload["safe"],
        }

    monkeypatch.setattr(
        chat_response_module,
        "generate_assistant_reply",
        fake_generate_assistant_reply,
    )
    monkeypatch.setattr(chat_response_module, "enforce_policy", fake_enforce_policy)
    monkeypatch.setattr(chat_response_module, "qc_shorten", failing_qc_shorten)
    monkeypatch.setattr(chat_response_module, "normalize_assistant_payload", fake_normalize)

    result = asyncio.run(
        ChatResponseService(logger).generate(
            user_message="Сделай пост",
            summary="",
            facts_json={},
            last_messages=[],
        )
    )

    assert result == {"reply": "Raw", "safe": True}
    assert logger.exceptions == ["qc_shorten failed unexpectedly error_type=RuntimeError"]
    assert policy_calls == [
        {"reply": "Raw"},
        {"reply": "Raw", "safe": True},
    ]


@pytest.mark.parametrize("message,subjects,response,expected_rows", [
    (
        "Сравни Telegram и электронную почту для вымышленной доставки книг. "
        "Ответь только таблицей из двух столбцов с одной строкой данных.",
        ["Telegram", "электронную почту"],
        {"headers": ["Канал", "Преимущества"], "options": {"option_0": ["Быстрая доставка сообщений"]}},
        ["Вариант|Сравнение", "Telegram / электронную почту|Telegram — Быстрая доставка сообщений / электронную почту — Нет данных"],
    ),
    (
        "Сравни Telegram и Email. Ответь только таблицей с одной строкой данных и двумя столбцами.",
        ["Telegram", "Email"],
        {"headers": ["Левый столбец", "Правый столбец"],
         "options": {"option_0": ["Telegram"], "option_1": ["Email"]}},
        ["Вариант|Сравнение", "Telegram / Email|Telegram — Нет данных / Email — Нет данных"],
    ),
    (
        "Сравни Telegram, VK и email для доставки. Ответь только таблицей.",
        ["Telegram", "VK", "email"],
        {"headers": ["Канал", "Применение"], "options": {
            "option_0": ["Уведомления"], "option_1": ["Подписчики"], "option_2": ["Подтверждения"]}},
        ["Канал|Применение", "Telegram|Уведомления", "VK|Подписчики", "email|Подтверждения"],
    ),
    (
        "Сравни бумажную книгу и электронную книгу. Ответь только таблицей со столбцами «Товар», «Плюсы», «Риски».",
        ["бумажную книгу", "электронную книгу"],
        {"headers": ["Неверная шапка"], "options": {
            "option_0": ["Физический экземпляр", "Затраты на доставку"], "option_1": ["Доступ после покупки", None]}},
        ["Товар|Плюсы|Риски", "бумажную книгу|Физический экземпляр|Затраты на доставку", "электронную книгу|Доступ после покупки|Нет данных"],
    ),
    (
        "Сравни поиск, рекламу в сообществах и партнёрства. Выбери лучший вариант. Ответь только таблицей.",
        ["поиск", "рекламу в сообществах", "партнёрства"],
        {"headers": ["Подход", "Аргумент"], "options": {
            "option_0": ["Захватывает сформированный спрос"], "option_1": ["Охват 55%"]}, "winner": "option_0"},
        ["Подход|Аргумент", "поиск (рекомендация)|Захватывает сформированный спрос",
         "рекламу в сообществах|Нет данных", "партнёрства|Нет данных"],
    ),
])
def test_comparison_table_preserves_all_subjects(monkeypatch, message, subjects, response, expected_rows):
    provider = AsyncMock(return_value=(json.dumps(response, ensure_ascii=False), {}))
    monkeypatch.setattr(assistant_core, "openai_chat", provider)
    result = asyncio.run(ChatResponseService().generate(
        user_message=message, summary="", facts_json={},
        last_messages=[{"role": "assistant", "text": "Ранее обсудили только Telegram."}],
    ))
    expected = dict(zip((f"option_{i}" for i in range(len(subjects))), subjects, strict=True))
    request = provider.await_args.kwargs
    payload = json.loads(request["messages"][1]["content"].removeprefix("INPUT_JSON:\n"))
    assert payload["comparison_subjects"] == expected
    assert request["response_format"]["schema"]["properties"]["options"]["required"] == list(expected)
    assert "Fictional scenarios still allow qualitative comparisons" in request["messages"][0]["content"]
    assert "plain-text pipe-delimited" not in request["messages"][0]["content"]
    assert result == {"reply": "\n".join(expected_rows), "actions": [], "follow_up_question": None}
    provider.assert_awaited_once()


def test_workspace_previous_answer_table_uses_the_most_recent_pair(monkeypatch):
    provider = AsyncMock(return_value=(json.dumps({
        "rows": [["Момент", "Действие"], ["Утро", "Дегустация"], ["После", "Отзывы"]],
    }, ensure_ascii=False), {}))
    monkeypatch.setattr(assistant_core, "openai_chat", provider)
    result = asyncio.run(ChatResponseService().generate(
        user_message="Представь предыдущий ответ в виде таблицы из трёх строк",
        summary="", facts_json={},
        last_messages=[
            {"role": "user", "text": "Как продвигать кофейню?"},
            {"role": "assistant", "text": "Карта лояльности и дегустации."},
            {"role": "user", "text": "Подробнее про дегустацию."},
            {"role": "assistant", "text": "Утренняя дегустация и сбор отзывов после неё."},
        ],
        workspace_dialogue=True,
    ))
    request = provider.await_args.kwargs
    payload = json.loads(request["messages"][1]["content"].removeprefix("INPUT_JSON:\n"))
    assert [turn["text"] for turn in payload["last_messages"]] == [
        "Подробнее про дегустацию.", "Утренняя дегустация и сбор отзывов после неё.",
    ]
    rows = request["response_format"]["schema"]["properties"]["rows"]
    assert rows["minItems"] == rows["maxItems"] == 3
    assert result["reply"] == "| Момент | Действие |\n| --- | --- |\n| Утро | Дегустация |\n| После | Отзывы |"
    provider.assert_awaited_once()


def test_workspace_explicit_point_sends_the_selected_numbered_item(monkeypatch):
    provider = AsyncMock(return_value=(json.dumps({"reply": "Доставляйте кофе в офисы утром."}), {}))
    monkeypatch.setattr(assistant_core, "openai_chat", provider)
    monkeypatch.setattr("app.services.chat_response_service.qc_shorten", AsyncMock(side_effect=lambda reply: reply))
    asyncio.run(ChatResponseService().generate(
        user_message="Подробнее распиши второй пункт",
        summary="", facts_json={},
        last_messages=[
            {"role": "user", "text": "Как продвигать кофейню?"},
            {"role": "assistant", "text": "1. Абонемент\n2. Доставка кофе в офисы\n3. Дегустации"},
        ],
        workspace_dialogue=True,
    ))
    request = provider.await_args.kwargs
    payload = json.loads(request["messages"][1]["content"].removeprefix("INPUT_JSON:\n"))
    assert payload["referenced_point"] == {"number": 2, "text": "Доставка кофе в офисы"}
    assert payload["last_messages"][-1]["text"] == "2. Доставка кофе в офисы"


@pytest.mark.parametrize(("reply", "accepted"), [
    ("Как организовать доставку кофе в офисы?", True),
    ("Доставляйте кофе в офисы утром.", False),
])
def test_workspace_rewrites_the_selected_topic_as_one_question(monkeypatch, reply, accepted):
    provider = AsyncMock(return_value=(json.dumps({"reply": reply}), {}))
    monkeypatch.setattr(assistant_core, "openai_chat", provider)
    monkeypatch.setattr("app.services.chat_response_service.qc_shorten", AsyncMock(side_effect=lambda value: value))
    result = asyncio.run(ChatResponseService().generate(
        user_message="Вторую тему из твоего предыдущего ответа перепиши одной фразой в форме вопроса.",
        summary="", facts_json={},
        last_messages=[
            {"role": "user", "text": "Предложи три темы."},
            {"role": "assistant", "text": "1. Абонемент\n2. Доставка кофе в офисы\n3. Дегустации"},
        ],
        workspace_dialogue=True,
    ))
    request = provider.await_args.kwargs
    packet = json.loads(request["messages"][1]["content"].removeprefix("INPUT_JSON:\n"))
    assert packet["referenced_point"] == {"number": 2, "text": "Доставка кофе в офисы"}
    assert "Return exactly one question" in request["messages"][0]["content"]
    assert result == {"reply": reply if accepted else "", "actions": [], "follow_up_question": None}
    provider.assert_awaited_once()


@pytest.mark.parametrize("message,maximum", [
    ("Определи конверсию максимум в шести словах.", 6),
    ("Назови метрику. Максимум семь слов.", 7),
    ("Коротко ответь, максимум в 8 словах.", 8),
])
def test_maximum_in_words_accepts_prepositional_and_plain_counts(message, maximum):
    from app.services.requested_reply_format import RequestedReplyFormat
    shape = RequestedReplyFormat.from_text(message)
    assert shape is not None
    assert shape.response_properties()["words"]["maxItems"] == maximum
    assert shape.accepts("Доля посетителей, совершивших целевое действие.")
    assert not shape.accepts("Доля посетителей, совершивших целевое действие. Считают в процентах от общего числа.")


@pytest.mark.parametrize("prompt,answer,minimum,maximum", [
    ("Ответь по-английски, ровно четыре слова. Зачем измерять конверсию?",
     "Identify missed sales opportunities.", 4, 4),
    ("In English, name a useful metric, at most six words.", "Cost per acquisition", 1, 6),
])
def test_explicit_language_and_spelled_word_limits(monkeypatch, prompt, answer, minimum, maximum):
    from app.services.requested_reply_format import RequestedReplyFormat
    shape = RequestedReplyFormat.from_text(prompt)
    assert shape is not None
    assert shape.accepts(answer) and not shape.accepts("Пользователь откликается на предложение")
    assert not shape.accepts("a b c d e f g")
    provider = AsyncMock(return_value=(json.dumps({"words": answer.split()}), {}))
    monkeypatch.setattr(assistant_core, "openai_chat", provider)
    reply = asyncio.run(ChatResponseService().generate(prompt, "", {}, []))
    assert reply["reply"] == answer
    schema = provider.call_args.kwargs["response_format"]["schema"]["properties"]["words"]
    assert schema["minItems"] == minimum and schema["maxItems"] == maximum
    assert "English" in provider.call_args.kwargs["messages"][0]["content"]
    provider.assert_awaited_once()


@pytest.mark.parametrize("answer", [
    "Коробка 5 л — 170 ₽. Закажите в чате.",
    "Встреча в пятницу — 25 €. Позвоните нам.",
])
def test_word_limited_copy_keeps_standalone_currency_and_dash(monkeypatch, answer):
    provider = AsyncMock(return_value=(json.dumps({"words": answer.split()}), {}))
    monkeypatch.setattr(assistant_core, "openai_chat", provider)
    reply = asyncio.run(ChatResponseService().generate(
        "Сократи объявление до 15 слов.", "", {}, [], workspace_dialogue=True))
    assert reply["reply"] == answer
    provider.assert_awaited_once()


@pytest.mark.parametrize("text,count", [
    ("We sold four items last week. Answer in one sentence.", None),
    ("A set with five items costs $60. Reply in one sentence.", None),
    ("I have 9 items in stock. Give two bullet points.", 2),
    ("One item was returned. Explain in one short sentence.", None),
    ("Give three items to check.", 3),
    ("Reply in three short items.", 3),
    ("List exactly four items.", 4),
])
def test_business_item_counts_are_not_answer_shape(text, count):
    from app.services.requested_reply_format import RequestedReplyFormat
    shape = RequestedReplyFormat.from_text(text)
    assert shape is not None and shape.items == count
    if count is None:
        assert shape.sentences == 1 and shape.accepts("How many inquiries did you receive?")


def test_punctuation_at_exact_word_limit_does_not_hide_extra_words():
    from app.services.requested_reply_format import RequestedReplyFormat
    shape = RequestedReplyFormat.from_text("Ответь ровно три слова.")
    rendered = shape.render({"words": ["Цена —", "170 ₽", "сегодня."]})
    assert rendered == "Цена — 170 ₽ сегодня." and shape.accepts(rendered)
    assert not shape.render({"words": ["Цена ниже", "170 ₽", "сегодня."]})
    assert not shape.render({"words": ["—", "€", "₽"]})
    assert not shape.accepts("Цена — 170 ₽ только сегодня.")


@pytest.mark.parametrize("workspace", [True, False])
def test_calendar_data_rows_survive_product_clarification(monkeypatch, workspace):
    message = ("Составь календарь публикаций на три дня. Таблица из трёх строк: дата, тема, CTA. "
               "Без скидок.\n\nУточнение пользователя:\nПакет 2 л, цена 350 ₽, заказ в чате.")
    rows = [["Дата", "Тема", "CTA"]] + [[str(day), "Пакет 2 л за 350 ₽", "Закажите в чате"]
                                         for day in (18, 19, 20)]
    table = "\n".join(" | ".join(row) for row in rows)
    provider = AsyncMock(return_value=(json.dumps({"rows": rows} if workspace else {"reply": table}), {}))
    monkeypatch.setattr(assistant_core, "openai_chat", provider)
    shorten = AsyncMock(side_effect=AssertionError("unexpected second call"))
    monkeypatch.setattr(chat_response_module, "qc_shorten", shorten)
    reply = asyncio.run(ChatResponseService().generate(message, "", {}, [], workspace_dialogue=workspace))
    provider.assert_awaited_once()
    shorten.assert_not_awaited()
    assert reply["reply"].count("2 л за 350 ₽") == 3
    if workspace:
        schema = provider.await_args.kwargs["response_format"]["schema"]["properties"]["rows"]
        assert schema["minItems"] == schema["maxItems"] == 4
        assert schema["items"]["minItems"] == schema["items"]["maxItems"] == 3
        assert reply["reply"].splitlines()[1] == "| --- | --- | --- |"
    else:
        assert reply["reply"] == table


def test_calendar_table_rejects_prose_without_changing_other_table_requests():
    from app.services.requested_reply_format import RequestedReplyFormat

    directive = "Таблица из двух строк: дата, событие."
    shape = RequestedReplyFormat.from_text("Подготовьте контент-план на два дня. " + directive)
    assert shape is not None and not shape.accepts("В пятницу пост. В субботу опрос.")
    assert not shape.accepts("Дата | Событие\nПятница | Пост")
    assert shape.accepts("Дата | Событие\nПятница | Пост\nСуббота | Опрос")
    assert RequestedReplyFormat.from_text("Проверь данные. " + directive) is None
    assert RequestedReplyFormat.from_text("Составь стратегию и календарь публикаций. " + directive) is None
    assert RequestedReplyFormat.from_text("Ответь только таблицей из двух строк.").table_rows == 2


@pytest.mark.parametrize("workspace", [True, False])
def test_short_metric_prompt_respects_the_actual_sales_environment(monkeypatch, workspace):
    message = "Как оценить витрину уличной лавки? Ответь одним предложением."
    provider = AsyncMock(return_value=(json.dumps({"reply": "Считайте долю остановившихся прохожих."}), {}))
    monkeypatch.setattr(assistant_core, "openai_chat", provider)
    asyncio.run(ChatResponseService().generate(message, "", {}, [], workspace_dialogue=workspace))
    system, wire = provider.await_args.kwargs["messages"]
    assert "physical" in system["content"] and "clicks" in system["content"]
    assert json.loads(wire["content"].removeprefix("INPUT_JSON:\n"))["last_user_message"] == message


@pytest.mark.parametrize("language,reply", [
    ("English", "How many inquiries did you receive last week?"),
    ("Russian", "Сколько обращений вы получили на прошлой неделе?"),
])
def test_sentence_language_is_a_bounded_answer_without_optional_shortening(monkeypatch, language, reply):
    from app.services.requested_reply_format import RequestedReplyFormat
    message = f"We sold three items. In one short {language} sentence ask for the missing figure."
    shape = RequestedReplyFormat.from_text(message)
    assert shape and shape.items is None and shape.sentences == 1 and shape.language == language
    assert shape.accepts(reply) and not shape.accepts(reply + " " + reply)
    assert not shape.accepts("Нет данных." if language == "English" else "No data.")
    provider = AsyncMock(return_value=(json.dumps({"reply": reply}), {}))
    monkeypatch.setattr(assistant_core, "openai_chat", provider)
    shorten = AsyncMock(side_effect=AssertionError("unexpected extra call"))
    monkeypatch.setattr("app.services.chat_response_service.qc_shorten", shorten)
    output = asyncio.run(ChatResponseService().generate(message, "", {}, [], workspace_dialogue=True))
    assert output["reply"] == reply
    provider.assert_awaited_once()
    shorten.assert_not_awaited()
    assert f"entire answer in {language}" in provider.await_args.kwargs["messages"][0]["content"]
    assert RequestedReplyFormat.from_text("Our brochure contains one English sentence.") is None


@pytest.mark.parametrize("background", [
    "We use one English sentence in the ad.",
    "Our pitch is written in one English sentence.",
    "Our ads give two Russian sentences as examples.",
])
def test_language_description_does_not_demote_a_strategy_to_a_short_reply(background):
    from app.marketing_copilot import ExecutionPolicy
    from app.marketing_copilot.contracts import ExecutionMode, IntentKind
    from app.marketing_orchestrator import PlanningContext
    from app.services.requested_reply_format import RequestedReplyFormat
    from tests.test_marketing_copilot import intent

    text = background + " Propose a marketing strategy with channels, stages and KPIs."
    policy = ExecutionPolicy().decide(intent(IntentKind.MARKETING_STRATEGY), PlanningContext(), message=text)
    assert policy.mode is ExecutionMode.WORKFLOW
    assert not RequestedReplyFormat.requests_bounded_reply(text)
    assert RequestedReplyFormat.from_text("Please reply in two short English sentences.").sentences == 2
