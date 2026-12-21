"""A completed invalid output can be repaired within the same durable claim."""
import asyncio
import json
from unittest.mock import AsyncMock
from uuid import UUID

import pytest

from app.llm.provider_admission import ProviderDispatchPaused
from app.marketing_copilot.api_errors import ProviderUnavailable
from app.marketing_copilot.mentor import CaseMentorService, context_packet, explanation
from app.marketing_copilot.mentor_contracts import MentorQuestion
from app.marketing_copilot.mentor_grounding import MentorGroundingError
from app.services import telegram_brand_selection, workspace_execution
from tests.test_case_mentor import case


@pytest.mark.parametrize(("events", "calls", "success"), [
    (["Формат ограничен тридцатью пятью миллиметрами.", "Стеклянные пластины вне услуги."], 2, True),
    (["Формат ограничен тридцатью пятью миллиметрами."] * 2, 2, False),
    ([TimeoutError()], 1, False),
    (["Формат ограничен тридцатью пятью миллиметрами.", ProviderDispatchPaused()], 2, False),
    ([MentorGroundingError("provider exception")], 1, False),
    (["Формат ограничен тридцатью пятью миллиметрами.", TimeoutError()], 2, False),
    (["Формат ограничен тридцатью пятью миллиметрами.", MentorGroundingError("provider exception")], 2, False),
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
    service._claim_question = AsyncMock(return_value=(context_packet(
        explanation(run_id, plan, saved), [], [], question.question,
        reported_inputs=["Фотонегативы 35 мм.", "Стеклянные пластины и видео не принимаются."],
    ), None))
    service._finish_question = AsyncMock()
    if success:
        answer = asyncio.run(service.question(7, run_id, question))
        assert answer.paragraphs == ["Стеклянные пластины вне услуги."]
        assert service._finish_question.await_args.args[-1] == answer
    else:
        with pytest.raises(ProviderUnavailable):
            asyncio.run(service.question(7, run_id, question))
        assert service._finish_question.await_args.args[-1] is None
        assert service._finish_question.await_args.kwargs["rejected"] is isinstance(events[-1], (str, invalid_json, ProviderDispatchPaused))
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



@pytest.mark.parametrize("separate_blocks", [False, True])
def test_captured_customer_reply_recovery_keeps_wording_and_assessment(separate_blocks):
    question = MentorQuestion(request_key="qa-biz-15", question=(
        "Краеведческий кружок предлагает стеклянные пластины. Подготовь корректный ответ и оцени, "
        "считать ли запрос целевым. Ответь одним предложением, без пояснений."
    ))
    captured = (
        "«Спасибо за обращение: стеклянные пластины мы не оцифровываем; если у кружка есть "
        "семейные фотонегативы ৩৫ мм, можем обсудить их оцифровку с выездом и выдачей защищённой "
        "ссылки», — запрос на стеклянные пластины нецелевой для текущей услуги, но кружок может "
        "стать целевым при наличии подходящих негативов."
    )
    wording = "«Спасибо за предложение; стеклянные пластины мы не принимаем, оцифровываем семейные фотонегативы»"
    assessment = "Запрос нецелевой, поскольку материал не соответствует условиям услуги"
    recovered = (wording, assessment) if separate_blocks else (wording[:-1] + "». " + assessment + ".",)

    def wire(blocks):
        return json.dumps({"focus": "verification", "blocks": [
            {"text": value, "evidence_id": None} for value in blocks
        ]}, ensure_ascii=False)

    model = AsyncMock(side_effect=(wire((captured,)), wire(recovered)))
    run_id = "a" * 64
    plan, saved = case()
    service = CaseMentorService(None, None, model_call=model, structured_grounding=True)
    service._claim_question = AsyncMock(return_value=(context_packet(
        explanation(run_id, plan, saved), [], [], question.question,
        reported_inputs=["Фотонегативы 35 мм.", "Стеклянные пластины и видео не принимаются."],
    ), None))
    service._finish_question = AsyncMock()
    if separate_blocks:
        answer = asyncio.run(service.question(7, run_id, question))
        assert answer.paragraphs == [wording + " — " + assessment + "."]
    else:
        with pytest.raises(ProviderUnavailable):
            asyncio.run(service.question(7, run_id, question))
        assert service._finish_question.await_args.args[-1] is None
    assert model.await_count == 2
    assert "The server\njoins the blocks into one sentence" in model.await_args.kwargs["instruction"]


@pytest.mark.parametrize("lane", ["selected_telegram", "workspace"])
def test_scoped_mentor_rechecks_access_before_a_recovery_call(lane, monkeypatch):
    run_id = "a" * 64
    question = MentorQuestion(request_key="admission", question="Which channel should we promote?")
    plan, saved = case()
    packet = context_packet(explanation(run_id, plan, saved), [], [], question.question, reported_inputs=[])
    model = AsyncMock(return_value=json.dumps({
        "focus": "evidence", "blocks": [{"text": "Allocate 390 dollars.", "evidence_id": None}],
    }))
    service = CaseMentorService(None, None, model_call=model, structured_grounding=True)
    actor = 7
    reference = None
    if lane == "workspace":
        actor = workspace_execution.WorkspaceScope(
            owner_id=actor, org_id=UUID(int=1), project_id=UUID(int=2), thread_id=UUID(int=3),
            message_id=UUID(int=4), request_key="original", revision=1, membership_version=1, brand_version=1,
        )
        error = workspace_execution.WorkspaceAccessChanged
        module, check = workspace_execution, "_provider_check"
    else:
        reference = {"project_id": "project", "brand_version": 1, "proof_key": "link:fixture"}
        error = telegram_brand_selection.SelectionUnavailable
        module, check = telegram_brand_selection, "_recheck_generation_reference"
    admission = AsyncMock(side_effect=[None, error()])
    monkeypatch.setattr(module, check, admission)
    service._claim_question = AsyncMock(return_value=(packet, reference))
    service._finish_question = AsyncMock()

    with pytest.raises(ProviderUnavailable if lane == "workspace" else error):
        asyncio.run(service.question(actor, run_id, question))
    assert service._finish_question.await_args.kwargs["rejected"] is False

    assert admission.await_count == 2
    model.assert_awaited_once()
    service._finish_question.assert_awaited_once()
    assert service._finish_question.await_args.args[-1] is None


def test_complete_comparison_is_persisted_without_a_provider_call():
    question = MentorQuestion(request_key="reply", question=(
        "Поставщик А берёт заказы от 100 единиц, о поставщике Б известен только регион. "
        "Обнови сравнение без заполнения неизвестных полей. Ответь одним предложением, без пояснений."
    ))
    model = AsyncMock()
    run_id = "a" * 64
    plan, saved = case()
    service = CaseMentorService(None, None, model_call=model, structured_grounding=True)
    service._claim_question = AsyncMock(return_value=(context_packet(
        explanation(run_id, plan, saved), [], [], question.question, reported_inputs=[],
    ), None))
    service._finish_question = AsyncMock()
    answer = asyncio.run(service.question(7, run_id, question))
    line, = answer.paragraphs
    assert "100 единиц" in line and "поставщике Б известен только регион" in line
    model.assert_not_awaited()
    service._finish_question.assert_awaited_once()
