"""Scoped Case Mentor. Synthetic model output only."""
import asyncio
import json

import pytest
from jsonschema import Draft202012Validator

from app.marketing_copilot.channel_scope import outside_channels
from app.marketing_copilot.mentor import MentorAnswerRejected
from tests.postgresql_support import mvp_database
from tests.test_mentor_strategy_limits import _service


SCOPE = "Только Telegram."


def action(*targets, index=0, kind="publish", sources=(), topics=()):
    return dict(block_index=index, action=kind, target_channels=list(targets),
                source_channels=list(sources), mentioned_channels=list(topics))


def wire(blocks, actions, *, structured=True):
    fields = ({"blocks": [{"text": text, "evidence_id": None} for text in blocks]} if structured else
              {"paragraphs": blocks, "source_sections": ["goal"], "unknowns": []})
    return {"focus": "alternative", **fields, "actions": actions}


def check(blocks, actions, blocked, *, structured=True, question="Что делать?", channels=SCOPE):
    service, operation = _service(question, "", channels=channels)
    service.structured_grounding = structured
    payload = wire(blocks, actions, structured=structured)
    service.model_call.return_value = json.dumps(payload)
    if blocked:
        with pytest.raises(MentorAnswerRejected):
            asyncio.run(operation)
        diagnostic = service._finish_question.await_args.kwargs["diagnostic"]
        assert diagnostic["failed_rule"] == "channel_scope"
        assert service._finish_question.await_args.args[-1] is None
    else:
        answer = asyncio.run(operation)
        assert answer.paragraphs == blocks
        assert "actions" not in answer.model_dump()
    service.model_call.assert_awaited_once()
    request = service.model_call.await_args.kwargs
    assert "target_channels" in request["instruction"]
    schema = request["response_schema"]
    assert "actions" in schema["required"]
    Draft202012Validator(schema).validate(payload)


@pytest.mark.parametrize("text,blocked", [
    ("Поделитесь в Telegram инструкцией, как создать группу в ВК.", False),
    ("В Telegram опубликуйте сравнение тарифов ВК и Telegram.", False),
    ("Канал публикации — ВК. Опубликуйте там анонс.", True),
    ("Скопируйте пост из Telegram в ВК.", True),
], ids=["TL5", "TL6", "TL7", "TL8"])
def test_w113_reproduction(text, blocked):
    assert outside_channels(text, SCOPE) is blocked

    check([text], [action("telegram", topics=["vk"])] if not blocked else [], blocked)


@pytest.mark.parametrize("structured", [False, True])
@pytest.mark.parametrize("text,actions,blocked", [
    ("Опубликуйте в ВК.", [action("telegram")], True),
    ("Опубликуйте в Telegram.", [action("vk")], True),
    ("Опубликуйте в Telegram.", [], True),
    ("Опубликуйте в Telegram.", [action("telegram", index=1)], True),
    ("Опубликуйте в Telegram.", [action("telegram", topics=["vk"])], True),
    ("Опубликуйте в Telegram.", [action("telegram")], False),
    ("В ВК и Telegram разная аудитория.", [], False),
    ("Опубликуйте в Telegram пост о ВК.", [action("telegram", topics=["vk"])], False),
    ("Канал публикации — ВК. Опубликуйте там анонс.", [action("telegram")], True),
    ("Скопируйте пост из ВК в Telegram.", [action("telegram", kind="copy", sources=["vk"])], False),
    ("Скопируйте пост из ВК в Telegram.", [action("telegram", kind="copy")], True),
    ("Скопируйте пост из Telegram в ВК.", [action("telegram", kind="copy", sources=["vk"])], True),
    ("Сделайте кросспостинг в Telegram и ВК.", [action("telegram", kind="crosspost", topics=["vk"])], True),
    ("Перенесите пост из Telegram в ВК.", [action("vk", kind="move", sources=["telegram"])], True),
    ("В Telegram запланируйте пост.", [action("telegram", kind="schedule")], False),
    ("Не публикуйте в ВК.", [], False),
    ("Раньше вы советовали «Разместите пост в ВК».", [], False),
    ("Отправной точкой пусть станет ВК.", [action("vk", kind="promote")], True),
    ("Опубликуйте в Telegram. В ВК — копию.", [action("telegram")], True),
])
def test_action_contract(text, actions, blocked, structured):
    check([text], actions, blocked, structured=structured)


def test_multiple_actions_and_scope_change():
    blocks = ["Опубликуйте пост в Telegram.", "Продублируйте в ВК."]
    actions = [action("telegram"), action("vk", index=1, kind="copy")]
    check(blocks, actions, True)
    check(blocks, actions, False, question="Теперь только Telegram и ВК.")
    check(blocks, list(reversed([action("telegram", index=1), action("vk")])), True,
          question="Теперь только Telegram и ВК.")
    check(["Канал публикации — ВК.", "Опубликуйте там анонс."], [], True)
    check(["Опубликуйте пост в Telegram.", "Продублируйте в ВК."], [action("telegram")], True)


def test_repair_keeps_action_contract_and_rechecks_text():
    service, operation = _service("Что делать?", "", channels=SCOPE)
    service.model_call.side_effect = [
        json.dumps(wire(["Сделайте 23 публикации."], [])),
        json.dumps(wire(["Опубликуйте в ВК."], [action("telegram")])),
    ]
    with pytest.raises(MentorAnswerRejected):
        asyncio.run(operation)
    diag = service._finish_question.await_args.kwargs["diagnostic"]
    assert diag["failed_rule"] == "channel_scope"
    assert diag["attempts"] == service.model_call.await_count == 2
    for call in service.model_call.await_args_list:
        assert "actions" in call.kwargs["response_schema"]["required"]


def test_new_scoped_generation_must_have_declarations():
    service, operation = _service("Что делать?", "", channels=SCOPE)
    incomplete = wire(["Сравните ВК и Telegram."], [])
    incomplete.pop("actions")
    service.model_call.return_value = json.dumps(incomplete)
    with pytest.raises(MentorAnswerRejected):
        asyncio.run(operation)
    assert service._finish_question.await_args.kwargs["diagnostic"]["failed_rule"] == "answer_schema"
    service.model_call.assert_awaited_once()


@pytest.mark.parametrize("text,blocked", [
    ("В Telegram поделитесь обзором сообществ ВК.", False),
    ("Для публикации выберите ВК. Разместите там афишу.", True),
    ("Для публикации выберите ВК. Не размещайте там афишу.", False),
    ("В Telegram поделитесь обзором сообществ, а в ВК — копией.", True),
    ("Опубликуйте обзор в ВК.", True),
    ("Канал публикации — ВК\nОпубликуйте там анонс.", True),
    ("Ваш канал публикации — ВК. Опубликуйте там анонс.", True),
    ("Telegram — источник. ВК — канал публикации. Опубликуйте там анонс.", True),
    ("Опубликуйте в Telegram. Дублируйте в ВК.", True),
    ("В Telegram расскажите, как опубликовать пост в ВК.", False),
])
def test_role_contrasts(text, blocked):
    assert outside_channels(text, SCOPE) is blocked


def test_owner_scope_outlives_context_window_and_restart(mvp_database, monkeypatch):
    from uuid import uuid4

    from app.config import settings
    from app.marketing_copilot.contracts import IntentKind
    from app.marketing_copilot.mentor import CaseMentorService
    from app.marketing_copilot.mentor_contracts import MentorQuestion
    from tests.test_case_mentor_dialogue_postgresql import completed_case
    from tests.test_copilot_api_postgresql import configured, remove_actor
    from tests.test_strategy_builder import StrategyModel

    monkeypatch.setattr(settings, "BOT_BACKEND_TOKEN", "api-test")

    async def exercise():
        actor = int(uuid4().hex[:12], 16)
        api = configured(mvp_database, IntentKind.MARKETING_STRATEGY, module_model=StrategyModel(use_parents=True))
        packets = []

        async def model(*, text, **kwargs):
            packet = json.loads(text)
            packets.append(packet)
            if packet["current_question"] == "Что опубликовать?":
                return json.dumps(wire(["Опубликуйте в ВК."], [action("vk")]))
            return json.dumps(wire(["Оцените спрос."], []))

        def restart():
            return CaseMentorService(mvp_database, api.copilot.graph_service, model_call=model, structured_grounding=True)

        try:
            rid = await completed_case(mvp_database, api, actor)
            service = restart()
            for i in range(13):
                question = "Теперь только Telegram." if not i else "Что дальше?"
                await service.question(actor, rid, MentorQuestion(request_key=f"ask{i}", question=question))
            fresh = restart()
            with pytest.raises(MentorAnswerRejected):
                await fresh.question(actor, rid, MentorQuestion(request_key="late", question="Что опубликовать?"))
            assert packets[-1]["channel_scope"] == "Теперь только Telegram."
            assert len(packets[-1]["dialogue"]) == 12
            assert all(turn["user"] == "Что дальше?" for turn in packets[-1]["dialogue"])
            assert len((await fresh.history(actor, rid)).turns) == 13
        finally:
            await remove_actor(mvp_database, actor)

    asyncio.run(exercise())
