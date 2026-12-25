"""A saved suggestion survives a restart without becoming financial evidence."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from jsonschema import Draft202012Validator

from app.marketing_copilot.mentor import CaseMentorService, MentorAnswerRejected, context_packet, structured_quantity_check
from app.marketing_copilot.mentor_contracts import MentorAnswer, MentorQuestion, MentorTurn
from app.marketing_copilot.mentor_grounding import MentorGroundingError, validate_quantitative_lines
from app.marketing_copilot.mentor_structured import evidence_catalog
from tests.postgresql_support import mvp_database

CASE = SimpleNamespace(run_id="a" * 64, sections=[])
BUDGET = "Бюджет 50 000 ₽. Как распределить?"
HALF = "А если первую часть уменьшить вдвое?"
RATIONALE = "Уделите основное внимание текущей аудитории. Остановите тест при исчерпании свободных мест."


def turn(question, *lines):
    answer = MentorAnswer(run_id=CASE.run_id, question=question, focus="resources", paragraphs=list(lines))
    return MentorTurn(request_key="previous", question=question, answer=answer)


def ask(question, prior, *, model=None, structured=True):
    service = CaseMentorService(None, None, model_call=model or AsyncMock(side_effect=AssertionError("unexpected call")),
                                structured_grounding=structured)
    packet = context_packet(CASE, prior, [], question, reported_inputs=[] if structured else None)
    service._claim_question = AsyncMock(return_value=(packet, None))
    service._finish_question = AsyncMock()
    result = asyncio.run(service.question(1, CASE.run_id, MentorQuestion(question=question, request_key="current")))
    assert service._finish_question.await_args.args[-1] == result
    return result


@pytest.mark.parametrize("structured", [False, True])
def test_proposed_split_then_reopen_and_halve_without_another_generation(structured):
    async def generate(**kwargs):
        data = {"focus": "resources", "test_share_percent": 60}
        if structured:
            data.update(blocks=[{"text": RATIONALE, "evidence_id": None}])
        else:
            data.update(paragraphs=[RATIONALE], source_sections=["inputs"], unknowns=[])
        Draft202012Validator(kwargs["response_schema"]).validate(data)
        return json.dumps(data)

    model = AsyncMock(side_effect=generate)
    first = ask(BUDGET, [], model=model, structured=structured)
    assert "30 000 ₽ на основной тест и 20 000 ₽ на проверку альтернативы" in first.paragraphs[0]
    prior = [turn(BUDGET, *first.paragraphs)]
    before = prior[0].model_dump_json()
    answer = ask(HALF, prior, structured=structured)
    assert "с 30 000 ₽ до 15 000 ₽" in answer.paragraphs[0] and "20 000 ₽" in answer.paragraphs[0]
    assert "35 000 ₽ из 50 000 ₽" in answer.paragraphs[1] and "остаток — 15 000 ₽" in answer.paragraphs[1]
    packet = context_packet(CASE, prior + [turn(HALF, *answer.paragraphs)], [], "Почему?", reported_inputs=[])
    assert packet["dialogue"][-1]["assistant"] == "\n".join(answer.paragraphs)
    assert packet["dialogue"][0]["proposal"]["authority"] == "model_recommendation"
    assert all("30 000" not in record.text for record in evidence_catalog(
        packet, quantity_check=structured_quantity_check).values())
    with pytest.raises(MentorGroundingError):
        validate_quantitative_lines(first.paragraphs, packet, quantity_check=structured_quantity_check)
    imperative = ask("Уменьши первую часть вдвое", prior, structured=structured)
    assert imperative.paragraphs == answer.paragraphs
    assert before == prior[0].model_dump_json() and model.await_count == 1


@pytest.mark.parametrize("question", [
    "Теперь бюджет 40 000 ₽. Что изменить?",
    "Как изменить план, если срок сократили до недели?",
    "Предложи решение только для родителей.",
    "Почему выбрали предыдущий вариант?",
    "Сравни варианты по стоимости проверки.",
    "Отказываемся от Telegram. Как пересмотреть план?",
    "Нельзя использовать фото клиентов. Как изменить публикации?",
    "Выпускаем два поста в неделю. Что оставить?",
])
def test_latest_constraint_reaches_model_with_safe_recommendation(question):
    previous = turn(BUDGET, "Рекомендую 30 000 ₽ на рекламу и 20 000 ₽ на контент.", RATIONALE,
                    "Результат обеспечен за 99 дней.")
    response = {"focus": "resources", "blocks": [{"text": "Пересмотрите приоритеты с учётом ограничения.",
                                                   "evidence_id": None}], "actions": []}

    async def generate(**kwargs):
        if "actions" not in kwargs["response_schema"]["properties"]:
            response.pop("actions")
        return json.dumps(response)

    model = AsyncMock(side_effect=generate)
    ask(question, [previous], model=model)
    packet = json.loads(model.await_args.kwargs["text"])
    assert packet["current_question"] == question
    assert packet["dialogue"][0]["proposal"]["parts"] == [30000, 20000]
    assert RATIONALE in packet["dialogue"][0]["assistant"]
    assert "99 дней" not in str(packet)
    assert "99 дней" in previous.answer.paragraphs[-1]


@pytest.mark.parametrize("prior", [
    [turn(BUDGET, "Рекомендую 30 000 ₽ и 20 000 ₽.", "Альтернатива 45 000 ₽ и 5 000 ₽.")],
    [], [turn(BUDGET, "Рекомендую 40 000 ₽ и 20 000 ₽.")],
    [turn("Бюджет 50 000 ₽ или 60 000 ₽?", "Рекомендую 30 000 ₽ и 20 000 ₽.")],
    [turn(BUDGET, "Рекомендую 30 000 ₽ и 20 000 ₽.", "Предлагаю 10 000 ₽ и 40 000 ₽.")],
    [turn(BUDGET, "Рекомендую 30 000 ₽ и 20 000 ₽."), turn("Бюджет теперь 20 000 ₽.", "Сократим тест.")],
])
def test_unresolved_reference_asks_for_amount_and_budget(prior):
    answer = ask(HALF, prior)
    assert answer.focus == "verification" and "Какую сумму" in answer.paragraphs[0]


@pytest.mark.parametrize("percent", [0, 100, -1, 150, True, "60"])
def test_invalid_share_is_terminal(percent):
    model = AsyncMock(return_value=json.dumps({"focus": "resources", "test_share_percent": percent,
                                               "blocks": [{"text": RATIONALE, "evidence_id": None}]}))
    with pytest.raises(MentorAnswerRejected):
        ask(BUDGET, [], model=model)
    assert model.await_count == 1


def test_revalidate_attributed_quote_and_keep_complete_paragraphs():
    question = "Поставщик принимает заказы от 100 единиц."
    first = context_packet(CASE, [], [], question, reported_inputs=[])
    quote = next(iter(evidence_catalog(first, quantity_check=structured_quantity_check).values())).render()
    prior = turn(question, quote, RATIONALE, "Расширение " * 220, "Продано 999 единиц.")
    packet = context_packet(CASE, [prior], [], "Сравните варианты.", reported_inputs=[])
    assert packet["dialogue"][0]["assistant"] == quote + "\n" + RATIONALE
    assert packet["dialogue"][0]["assistant_truncated"]
    assert "999" not in str(packet)


def test_only_authenticated_quotes_are_excluded_from_allocation_ambiguity():
    packet = context_packet(CASE, [], [], BUDGET, reported_inputs=[])
    quote = next(iter(evidence_catalog(packet, quantity_check=structured_quantity_check).values())).render()
    split = "Рекомендую 30 000 ₽ и 20 000 ₽."
    assert ask(HALF, [turn(BUDGET, split, quote)]).focus == "resources"
    assert ask(HALF, [turn(BUDGET, split, quote.replace("50", "90"))]).focus == "verification"


def test_legacy_amounts_are_recomputed_including_kopecks():
    prior = turn("Бюджет 50 000 ₽.", "Рекомендую 30 001 и 19 999 ₽.")
    result = ask(HALF, [prior])
    assert "15 000,50 ₽" in result.paragraphs[0]
    assert "34 999,50 ₽" in result.paragraphs[1]


def test_budget_proposal_roundtrip_in_disposable_database(mvp_database, monkeypatch):
    from uuid import uuid4

    from app.config import settings
    from app.marketing_copilot.contracts import IntentKind
    from tests.test_case_mentor_dialogue_postgresql import completed_case
    from tests.test_copilot_api_postgresql import configured, remove_actor
    from tests.test_strategy_builder import StrategyModel

    monkeypatch.setattr(settings, "BOT_BACKEND_TOKEN", "api-test")

    async def exercise():
        actor = int(uuid4().hex[:12], 16)
        stub = AsyncMock(return_value=json.dumps({"focus": "resources", "test_share_percent": 60,
                                                   "blocks": [{"text": RATIONALE, "evidence_id": None}]}))
        api = configured(mvp_database, IntentKind.MARKETING_STRATEGY, module_model=StrategyModel(use_parents=True))

        def restart():
            return CaseMentorService(mvp_database, api.copilot.graph_service, model_call=stub, structured_grounding=True)

        try:
            rid = await completed_case(mvp_database, api, actor)
            original = MentorQuestion(request_key="initial", question=BUDGET)
            followup = MentorQuestion(request_key="half", question=HALF)
            first = await restart().question(actor, rid, original)
            second = await restart().question(actor, rid, followup)
            assert "30 000 ₽" in first.paragraphs[0] and "35 000 ₽" in second.paragraphs[1]
            assert await restart().question(actor, rid, followup) == second
            assert [t.answer for t in (await restart().history(actor, rid)).turns] == [first, second]
            assert stub.await_count == 1
        finally:
            await remove_actor(mvp_database, actor)

    asyncio.run(exercise())


def test_later_numbers_do_not_retroactively_authorize_old_claims():
    prior = turn("Какое ограничение?", "Сорок.", "Выездов 45.", RATIONALE)
    report = {"notes": "Выездов 45.", "metrics": "", "outcome": "worked"}
    after = context_packet(CASE, [prior], [report], "Выездов 45.", reported_inputs=[], prior_report_counts=[0])
    before = context_packet(CASE, [prior], [report], "Выездов 45.", reported_inputs=[], prior_report_counts=[1])
    assert after["dialogue"][0]["assistant"] == RATIONALE
    assert before["dialogue"][0]["assistant"] == "Выездов 45.\n" + RATIONALE
    assert after["feedback"] == before["feedback"]


@pytest.mark.parametrize(("question", "expected"), [
    ("Оставь прежний бюджет", "общий бюджет"),
    ("Верни предыдущий вариант", "срок"),
    ("Верни прежнюю версию.", "канал"),
])
def test_bare_restore_after_multiple_revisions_needs_a_reference(question, expected):
    earlier = turn("Бюджет 24 000 ₽. Предложи два варианта.", "Приглашение в ВК или рассылка.")
    allocation = turn(BUDGET, "Рекомендую 30 000 ₽ и 20 000 ₽.")
    revision = turn(HALF, *ask(HALF, [earlier, allocation]).paragraphs)
    history = [earlier, allocation, revision]
    if "бюджет" not in question:
        history.append(turn("Сделай вместо восьми недель четыре", "Сократите срок проверки вдвое."))
    answer = ask(question, history)
    assert answer.focus == "verification"
    assert expected in answer.paragraphs[0] and answer.paragraphs[0].endswith("?")


def test_identified_restore_does_not_override_an_explicit_amount():
    from app.marketing_copilot.mentor_recommendations import restore_clarification
    for question in ("Верни прежний бюджет 24 000 ₽.", "Почему выбрали предыдущий вариант?",
                     "Верни предыдущий вариант для рассылки.", "Верни второй канал"):
        assert restore_clarification(question) is None
