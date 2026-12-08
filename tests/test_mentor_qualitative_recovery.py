"""A completed invalid output can be repaired within the same durable claim."""
import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from app.marketing_copilot.api_errors import ProviderUnavailable
from app.marketing_copilot.mentor import CaseMentorService, context_packet, explanation
from app.marketing_copilot.mentor_contracts import MentorQuestion
from tests.test_case_mentor import case


@pytest.mark.parametrize(("events", "calls", "success"), [
    (["Формат ограничен тридцатью пятью миллиметрами.", "Стеклянные пластины вне услуги."], 2, True),
    (["Формат ограничен тридцатью пятью миллиметрами."] * 2, 2, False),
    ([TimeoutError()], 1, False),
    ([json.JSONDecodeError("Invalid", "", 0)], 1, False),
])
def test_qualitative_recovery_runs_only_after_completed_invalid_block(events, calls, success):
    question = MentorQuestion(request_key="reply", question=(
        "Краеведческий кружок предлагает стеклянные пластины. Подготовь корректный ответ и оцени, "
        "считать ли запрос целевым. Ответь одним предложением, без пояснений."
    ))
    invalid_json = json.JSONDecodeError
    model = AsyncMock(side_effect=[
        json.dumps({"focus": "evidence", "blocks": [{"text": event, "evidence_id": None}]})
        if isinstance(event, str) else "{" if isinstance(event, invalid_json) else event
        for event in events
    ])
    run_id = "a" * 64
    plan, saved = case()
    service = CaseMentorService(None, None, model_call=model, structured_grounding=True)
    service._claim_question = AsyncMock(return_value=context_packet(
        explanation(run_id, plan, saved), [], [], question.question,
        reported_inputs=["Фотонегативы 35 мм.", "Стеклянные пластины и видео не принимаются."],
    ))
    service._finish_question = AsyncMock()
    if success:
        answer = asyncio.run(service.question(7, run_id, question))
        assert answer.paragraphs == ["Стеклянные пластины вне услуги."]
        assert service._finish_question.await_args.args[-1] == answer
    else:
        with pytest.raises(ProviderUnavailable):
            asyncio.run(service.question(7, run_id, question))
        assert service._finish_question.await_args.args[-1] is None
    service._claim_question.assert_awaited_once()
    service._finish_question.assert_awaited_once()
    assert model.await_count == calls
    if calls == 2:
        original, recovery = (call.kwargs for call in model.await_args_list)
        assert "35 мм" in original["text"]
        assert "35 мм" not in recovery["text"]
        recovered_packet = json.loads(recovery["text"])
        assert "quantity_evidence" not in recovered_packet
        assert "Стеклянные пластины и видео не принимаются." in recovered_packet["reported_inputs"]
        assert recovered_packet["current_question"] == question.question
        fields = recovery["response_schema"]["$defs"]["AnswerBlock"]["properties"]
        assert fields["evidence_id"] == {"type": "null"}



def test_complete_comparison_is_persisted_without_a_provider_call():
    question = MentorQuestion(request_key="reply", question=(
        "Поставщик А берёт заказы от 100 единиц, о поставщике Б известен только регион. "
        "Обнови сравнение без заполнения неизвестных полей. Ответь одним предложением, без пояснений."
    ))
    model = AsyncMock()
    run_id = "a" * 64
    plan, saved = case()
    service = CaseMentorService(None, None, model_call=model, structured_grounding=True)
    service._claim_question = AsyncMock(return_value=context_packet(
        explanation(run_id, plan, saved), [], [], question.question, reported_inputs=[],
    ))
    service._finish_question = AsyncMock()
    answer = asyncio.run(service.question(7, run_id, question))
    line, = answer.paragraphs
    assert "100 единиц" in line and "поставщике Б известен только регион" in line
    model.assert_not_awaited()
    service._finish_question.assert_awaited_once()
