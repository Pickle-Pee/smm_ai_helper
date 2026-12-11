"""Exercise the Case Mentor generation boundary from the normal context packet."""
import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from app.marketing_copilot.api_errors import ProviderUnavailable
from app.marketing_copilot.mentor import CaseMentorService, context_packet, explanation, structured_quantity_check
from app.marketing_copilot.mentor_contracts import MentorAnswer, MentorQuestion, MentorTurn
from tests.test_case_mentor import case


@pytest.mark.parametrize("block", [
    {"text": "Рассчитайте маржу на 39 заказах.", "evidence_id": None},
    {"text": "Возьмите Ⅷ образцов.", "evidence_id": None},
    {"text": "Группа из четырёх участников.", "evidence_id": None},
    {"text": "На складе двадцать комплектов.", "evidence_id": None},
    {"text": "Кампания принесёт миллион заявок.", "evidence_id": None},
    {"text": "Группа из 3​4 участников.", "evidence_id": None},
    {"text": "Это гарантия роста.", "evidence_id": "known"},
    {"text": None, "evidence_id": "e999"},
    {"text": None, "evidence_id": None},
])
def test_structured_mentor_rejects_unbound_output_and_finishes_claim(block):
    async def provider(*, instruction, text, response_schema):
        data = json.loads(text)
        if block["evidence_id"] == "known":
            chosen = {**block, "evidence_id": data["quantity_evidence"][0]["evidence_id"]}
        else:
            chosen = block
        return json.dumps({"focus": "evidence", "blocks": [chosen]})

    model = AsyncMock(side_effect=provider)
    service = CaseMentorService(None, None, model_call=model, structured_grounding=True)
    question = MentorQuestion(request_key="new", question="В марте было 24 заявки. Как проверить качество?")
    plan, saved = case()
    service._claim_question = AsyncMock(return_value=(context_packet(
        explanation("a" * 64, plan, saved), [], [], question.question, reported_inputs=[]), None))
    service._finish_question = AsyncMock()
    with pytest.raises(ProviderUnavailable):
        asyncio.run(service.question(7, "a" * 64, question))
    model.assert_awaited_once()
    assert service._finish_question.await_args.args[-1] is None


def test_structured_mentor_preserves_current_report_and_excludes_ai_and_truncated_feedback():
    run_id = "a" * 64
    question = MentorQuestion(
        request_key="condition", question="Если есть остаток, цена в мае — 2 000 рублей за 5 книг. "
        "Ответь одним предложением, без пояснений."
    )
    prior = MentorTurn(request_key="prior", question="Что известно о продажах?", answer=MentorAnswer(
        run_id=run_id, question="Что известно о продажах?", focus="evidence",
        paragraphs=["AI утверждает, что есть 99 заказов."]))
    report = {"outcome": "applied", "notes": " " * 1001, "metrics": "Расход 60 рублей"}
    plan, saved = case()
    packet = context_packet(explanation(run_id, plan, saved), [prior], [report], question.question, reported_inputs=[])

    async def provider(*, instruction, text, response_schema):
        data = json.loads(text)
        record, = data["quantity_evidence"]
        assert "Если есть остаток" in record["text"]
        assert "99" not in record["text"]
        assert "60" not in record["text"]
        assert "Ответь" not in record["text"]
        properties = response_schema["$defs"]["AnswerBlock"]["properties"]
        assert properties["evidence_id"]["anyOf"][0]["enum"] == [record["evidence_id"]]
        assert properties["text"]["anyOf"][0]["pattern"] == "^[^0-9]+$"
        return json.dumps({"focus": "evidence", "blocks": [{"text": None, "evidence_id": record["evidence_id"]}]})

    model = AsyncMock(side_effect=provider)
    service = CaseMentorService(None, None, structured_grounding=True, model_call=model)
    service._claim_question = AsyncMock(return_value=(packet, None))
    service._finish_question = AsyncMock()
    result = asyncio.run(service.question(7, run_id, question))
    assert result.paragraphs == ["Из вашего запроса: «Если есть остаток, цена в мае — 2 000 ₽ за 5 книг.»"]
    model.assert_awaited_once()



def test_catalog_isolates_runs_and_preserves_ambiguous_historical_reports():
    from app.marketing_copilot.mentor_structured import evidence_catalog

    plan, saved = case()
    report = {
        "outcome": "applied",
        "notes": "За февраль сообщали 17 возвратов, но в пересчёте 27; период пересчёта неизвестен.",
        "metrics": "",
    }
    question = "Какие цифры прислал владелец?"
    first = context_packet(explanation("a" * 64, plan, saved), [], [report], question, reported_inputs=[])
    second = context_packet(explanation("b" * 64, plan, saved), [], [report], question, reported_inputs=[])
    first_record, = evidence_catalog(first, quantity_check=structured_quantity_check).values()
    second_record, = evidence_catalog(second, quantity_check=structured_quantity_check).values()
    assert first_record.evidence_id != second_record.evidence_id
    assert report["notes"] in first_record.render()
    assert "Ваш отчёт" in first_record.render()



def test_one_sentence_joins_advice_and_two_attributed_reports():
    from app.marketing_copilot.mentor_structured import Evidence, StructuredMentorGeneration, render_answer
    from app.services.requested_reply_format import RequestedReplyFormat

    shape = RequestedReplyFormat.from_text("Ответь одним предложением, без пояснений.")
    catalog = {
        "budget": Evidence("budget", "Вводные сохранённой стратегии", "Лимит расходов — 12 000 ₽ при дозаписи."),
        "leads": Evidence("leads", "Ваш отчёт", "В мае получено 18 заявок."),
    }
    proposal = "Оставьте канал с подтверждёнными заявками, следите за их стоимостью и не прогнозируйте продажи."
    generated = StructuredMentorGeneration(focus="evidence", blocks=[
        {"text": proposal, "evidence_id": None},
        {"text": None, "evidence_id": "budget"},
        {"text": None, "evidence_id": "leads"},
    ])
    answer, = render_answer(generated, catalog, shape, quantity_check=structured_quantity_check)
    assert shape.accepts(answer)
    assert proposal.removesuffix(".") in answer
    assert "Вводные сохранённой стратегии: «Лимит расходов — 12 000 ₽ при дозаписи»" in answer
    assert "Ваш отчёт: «В мае получено 18 заявок»" in answer


def test_impossible_word_limit_does_not_remove_selected_evidence():
    from app.marketing_copilot.mentor_grounding import MentorGroundingError
    from app.marketing_copilot.mentor_structured import Evidence, StructuredMentorGeneration, render_answer
    from app.services.requested_reply_format import RequestedReplyFormat

    shape = RequestedReplyFormat.from_text("Ответь одним предложением, до 3 слов.")
    catalog = {"budget": Evidence("budget", "Ваш отчёт", "Лимит — 12 000 ₽ при дозаписи.")}
    generated = StructuredMentorGeneration(focus="evidence", blocks=[
        {"text": "Пересмотрите расходы.", "evidence_id": None},
        {"text": None, "evidence_id": "budget"},
    ])
    with pytest.raises(MentorGroundingError, match="structured_reply_format"):
        render_answer(generated, catalog, shape, quantity_check=structured_quantity_check)


def test_completed_format_failure_allows_one_retry_with_the_same_scoped_catalog():
    question = MentorQuestion(request_key="format-recovery", question=(
        "Какие метрики отслеживать и какой прогноз нельзя обосновать? Ответь одним предложением."
    ))
    plan, saved = case()
    run_id = "a" * 64
    packet = context_packet(explanation(run_id, plan, saved), [], [], question.question, reported_inputs=[
        "Цель — 25 заявок за 5 недель.",
        "Расход 120 000 рублей. В прошлом месяце получили 40 заявок. Часть заявок не проверена.",
    ])
    advice = "Отслеживайте стоимость и качество заявок, а достижение цели считайте неподтверждённым."

    async def provider(*, instruction, text, response_schema):
        data = json.loads(text)
        if "The complete previous response could not fit" in instruction:
            blocks = [{"text": advice, "evidence_id": None}]
        else:
            blocks = [{"text": advice, "evidence_id": None}, *[
                {"text": None, "evidence_id": row["evidence_id"]} for row in data["quantity_evidence"]
            ]]
        return json.dumps({"focus": "verification", "blocks": blocks})

    model = AsyncMock(side_effect=provider)
    service = CaseMentorService(None, None, model_call=model, structured_grounding=True)
    service._claim_question = AsyncMock(return_value=(packet, None))
    service._finish_question = AsyncMock()
    result = asyncio.run(service.question(7, run_id, question))
    assert result.paragraphs == [advice]
    assert model.await_count == 2
    first, retry = model.await_args_list
    assert first.kwargs["text"] == retry.kwargs["text"]
    assert first.kwargs["response_schema"] == retry.kwargs["response_schema"]


def test_one_sentence_preserves_distinct_customer_wording_and_assessment():
    from app.marketing_copilot.mentor_structured import StructuredMentorGeneration, render_answer
    from app.services.requested_reply_format import RequestedReplyFormat

    shape = RequestedReplyFormat.from_text("Подготовь ответ и оцени запрос. Ответь одним предложением.")
    blocks = [
        {"text": "«Спасибо, мы работаем с фотонегативами, стеклянные пластины не принимаем.»", "evidence_id": None},
        {"text": "Считайте запрос нецелевым для текущего предложения.", "evidence_id": None},
    ]
    generated = StructuredMentorGeneration(focus="verification", blocks=blocks)
    answer, = render_answer(generated, {}, shape, quantity_check=structured_quantity_check)
    assert shape.accepts(answer)
    assert answer == ("«Спасибо, мы работаем с фотонегативами, стеклянные пластины не принимаем» — "
                      "Считайте запрос нецелевым для текущего предложения.")
