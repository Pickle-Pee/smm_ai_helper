"""Only closed server rules survive the executor and rejection boundaries."""
import asyncio
from dataclasses import replace
import json

import pytest

from app.marketing_copilot.mentor import MentorAnswerRejected
from app.marketing_orchestrator.strategy import AUDIENCE_MESSAGE_COUNT
from app.module_execution.executors.common import ExecutorOutputError
from app.module_execution.executors.rejections import executor_rejection, positioning_rejection
from app.module_registry import ModuleId
from tests.postgresql_support import mvp_database
from tests.test_mentor_strategy_limits import _service
from tests.test_module_executors import FakeModel, dispatch, fact, facts_for_module, request


@pytest.mark.parametrize("names,rule", [
    (("men", "women"), None),
    (("men", "young men"), "audience_overlap"),
    (("men", "PRIVATE_UNKNOWN"), "audience_not_grounded"),
])
def test_audience_word_boundaries_and_safe_rejection(names, rule):
    facts = tuple(replace(f, value="men; women; young men") if f.label == "target_or_target_hypothesis"
                  else f for f in facts_for_module(ModuleId.CREATOR)) + (fact(AUDIENCE_MESSAGE_COUNT, 2),)

    def variants(result, data):
        result["post"]["body"] = [{"audience": name, "text": f"PRIVATE_COPY {i}"}
                                  for i, name in enumerate(names)]

    req = request(ModuleId.CREATOR, facts=facts)
    if not rule:
        assert "women" in dispatch(req, FakeModel(variants)).payload["post"]["body"]
        return
    with pytest.raises(ExecutorOutputError) as caught:
        dispatch(req, FakeModel(variants))
    diagnostic = executor_rejection(caught.value)
    assert diagnostic["failed_rule"] == rule
    assert diagnostic["module"] == "CREATOR"
    assert "PRIVATE" not in json.dumps(diagnostic)


@pytest.mark.parametrize("decision,rule", [
    ({"status": "verified"}, None),
    ({"status": "blocked", "reason": "PRIVATE"}, "incomplete_review"),
    ({"status": "rejected", "assessment": "REJECT"}, "review_veto"),
    ({"status": "blocked", "output_fulfillment": {"PRIVATE": False}}, "output_unfulfilled"),
    ({}, "review_not_completed"),
])
def test_review_failure_is_closed(decision, rule):
    result = positioning_rejection({"draft": {"text": "PRIVATE"}, "decision": decision})
    if not rule:
        assert result is None
        return
    assert result["failed_rule"] == rule
    assert "PRIVATE" not in json.dumps(result)
    assert result["provider_response"] is None


def test_repair_keeps_rejection_boundary_without_copy():
    service, operation = _service("Ответь одним предложением.", "PRIVATE. Ещё фраза.")
    with pytest.raises(MentorAnswerRejected):
        asyncio.run(operation)
    diag = service._finish_question.await_args.kwargs["diagnostic"]
    assert diag["failed_rule"] == "requested_reply_format"
    assert diag["attempts"] == service.model_call.await_count == 2
    assert "PRIVATE" not in json.dumps(diag)


@pytest.mark.parametrize("exclude", [True, False])
def test_mentor_owner_opt_out_applies_to_generation_and_repair(exclude):
    instruction = "Не используй сохранённый профиль. " if exclude else ""
    service, operation = _service(instruction + "Ответь одним предложением.", "Фраза. Ещё фраза.")
    service._claim_question.return_value[0]["brand_profile"] = {"name": "PRIVATE_PROFILE"}
    with pytest.raises(MentorAnswerRejected):
        asyncio.run(operation)
    assert service.model_call.await_count == 2
    for call in service.model_call.await_args_list:
        assert ("PRIVATE_PROFILE" in call.kwargs["text"]) is not exclude


def test_native_executor_rule_persisted_without_public_detail(mvp_database):
    from unittest.mock import AsyncMock
    from uuid import uuid4
    from sqlalchemy import select
    from app.models import MarketingRun, User
    from app.marketing_copilot.api_contracts import ExecuteRequest
    from app.marketing_copilot.api_errors import ExecutionInvalid, ProviderUnavailable
    from app.marketing_copilot.contracts import IntentKind
    from tests.test_copilot_api_postgresql import configured, payload, remove_actor

    async def exercise():
        actor = int(uuid4().hex[:12], 16)
        model = AsyncMock(return_value="PRIVATE_INVALID_JSON")
        api = configured(mvp_database, IntentKind.POST_GENERATION, module_model=model)
        body = ExecuteRequest.model_validate(payload())
        try:
            with pytest.raises(ExecutionInvalid):
                await api.execute(actor, body)
            with pytest.raises(ProviderUnavailable):
                await api.execute(actor, body)
            model.assert_awaited_once()
            async with mvp_database() as db:
                owner = await db.scalar(select(User.id).where(User.telegram_id == actor))
                receipt = await db.get(MarketingRun, api.executions.identity(owner, body.request_key))
                assert receipt.state_json["outcome"] == "rejected"
                diagnostic = receipt.state_json["diagnostic"]
                assert diagnostic["failed_rule"] == "json_invalid"
                assert diagnostic["module"] == "CREATOR"
                assert "PRIVATE" not in str(receipt.state_json)
        finally:
            await remove_actor(mvp_database, actor)

    asyncio.run(exercise())
