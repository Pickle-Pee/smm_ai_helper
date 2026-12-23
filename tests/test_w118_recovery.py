"""Committed Mentor replay across service instances, without external services."""
import asyncio
import json
from uuid import uuid4

import pytest

from app.config import settings
from app.marketing_copilot.api_errors import CopilotAPIError
from app.marketing_copilot.contracts import IntentKind
from app.marketing_copilot.mentor import CaseMentorService
from app.marketing_copilot.mentor_contracts import MentorQuestion
from tests.postgresql_support import mvp_database
from tests.test_case_mentor_dialogue_postgresql import completed_case
from tests.test_copilot_api_postgresql import configured, remove_actor
from tests.test_strategy_builder import StrategyModel
from tests.test_w113_actions import wire
from tests.test_w118_scope import allowed


def test_replay_preserves_channels_across_window_and_local_clarification(mvp_database, monkeypatch):
    monkeypatch.setattr(settings, "BOT_BACKEND_TOKEN", "api-test")

    async def run():
        actor = int(uuid4().hex[:12], 16)
        api = configured(mvp_database, IntentKind.MARKETING_STRATEGY, module_model=StrategyModel(use_parents=True))
        packets = []

        async def model(*, text, **kwargs):
            packets.append(json.loads(text))
            return json.dumps(wire(["Сравните результаты."], []))

        def restart():
            return CaseMentorService(mvp_database, api.copilot.graph_service, model_call=model, structured_grounding=True)

        try:
            rid = await completed_case(mvp_database, api, actor)
            tg, vk = {"telegram"}, {"vk"}
            questions = [
                ("Только Telegram.", tg), ("Работаем только во ВКонтакте.", vk),
                *[("Что дальше?", vk)] * 8, ("Теперь используем оба канала.", tg | vk),
                ("Больше не используем Telegram.", vk), ("Что дальше?", vk),
                ("ВК больше не используем.", set()), ("Теперь только Telegram.", tg),
            ]
            saved = []
            for index, (text, expected) in enumerate(questions):
                request = MentorQuestion(request_key=f"turn-{index}", question=text)
                before = len(packets)
                answer = await restart().question(actor, rid, request)
                saved.append(answer)
                assert len(packets) == before + bool(expected)
                if expected:
                    assert allowed(packets[-1]["channel_scope"]) == expected
                    assert len(packets[-1]["dialogue"]) == min(index, 12)
                else:
                    assert "канал" in answer.paragraphs[0]
                assert await restart().question_by_key(actor, rid, request.request_key) == answer
                assert await restart().question(actor, rid, request) == answer
                assert len(packets) == before + bool(expected)
            assert [turn.answer for turn in (await restart().history(actor, rid)).turns] == saved
            with pytest.raises(CopilotAPIError):
                await restart().question_by_key(actor + 1, rid, "turn-0")
        finally:
            await remove_actor(mvp_database, actor)

    asyncio.run(run())
@pytest.mark.parametrize("structured", [False, True])
def test_rejected_answer_cannot_reinstate_revoked_permission(mvp_database, monkeypatch, structured):
    from app.marketing_copilot.mentor import MentorAnswerRejected
    from tests.test_w113_actions import action

    monkeypatch.setattr(settings, "BOT_BACKEND_TOKEN", "api-test")

    async def run():
        actor = int(uuid4().hex[:12], 16)
        api = configured(mvp_database, IntentKind.MARKETING_STRATEGY, module_model=StrategyModel(use_parents=True))
        packets = []

        async def model(*, text, **kwargs):
            packets.append(json.loads(text))
            return json.dumps(wire(["Разместите пост в Telegram."], [action("telegram")], structured=structured))

        def restart():
            return CaseMentorService(mvp_database, api.copilot.graph_service, model_call=model,
                                     structured_grounding=structured)

        try:
            rid = await completed_case(mvp_database, api, actor)
            await restart().question(actor, rid, MentorQuestion(request_key="first", question="Только Telegram."))
            for key, question in [("edit", "Только ВК. Telegram запрещён."), ("next", "Как быть?")]:
                with pytest.raises(MentorAnswerRejected):
                    await restart().question(actor, rid, MentorQuestion(request_key=key, question=question))
                assert allowed(packets[-1]["channel_scope"]) == {"vk"}
                assert len(packets[-1]["dialogue"]) == 1
            assert len((await restart().history(actor, rid)).turns) == 1
        finally:
            await remove_actor(mvp_database, actor)

    asyncio.run(run())
