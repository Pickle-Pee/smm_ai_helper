"""Offline case follow-ups over real strategy plans and sanitized provider outputs."""
import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from app.marketing_copilot import ExecutionPolicy, OrchestratorAdapter
from app.marketing_copilot.contracts import IntentKind
from app.marketing_copilot.mentor import CaseMentorService, MentorAnswerRejected, context_packet, explanation, strategy_limits
from app.marketing_copilot.mentor_contracts import MentorAnswer, MentorQuestion, MentorTurn
from app.marketing_orchestrator import MarketingOrchestratorPlanner
from app.module_registry import ModuleId, ModuleRegistry
from app.orchestration_runtime import PlanCompiler
from app.orchestration_runtime.serialization import plan_from_json, plan_to_json
from tests.test_case_mentor import case
from tests.test_marketing_copilot import intent
from tests.test_strategy_builder import strategy_context, strategy_executors


def _saved_node(message, evidence=None):
    context = strategy_context()
    proposal = intent(IntentKind.MARKETING_STRATEGY, requested_output="Стратегия")
    decision = ExecutionPolicy().decide(proposal, context)
    meaning, scoped = OrchestratorAdapter().adapt(decision, context, message=message, strategy_evidence=evidence)
    plan = MarketingOrchestratorPlanner().plan(meaning, scoped)
    compiled = PlanCompiler(ModuleRegistry.load("1.3.0"), strategy_executors()).compile(plan)
    restored = plan_from_json(plan_to_json(compiled))
    return next(node for node in restored.nodes if node.module_id is ModuleId.VIRTUAL_CMO)


def _mock_declarations(*blocks):
    # Simulate matching provider annotations for the original prose-only
    # regressions. Independent hand-authored claims live in test_w113_actions.
    from app.marketing_copilot.channel_scope import publication_targets

    return [dict(block_index=i, action="publish", target_channels=sorted(targets),
                 source_channels=[], mentioned_channels=[])
            for i, block in enumerate(blocks) if (targets := set(publication_targets(block)))]


def _service(question, advice, *, channels=None, previous=None):
    run_id = "a" * 64
    turns = [MentorTurn(request_key="prior", question=previous, answer=MentorAnswer(
        run_id=run_id, question=previous, focus="overview", paragraphs=["Сохранён ответ."]))] if previous else []
    packet = context_packet(explanation(run_id, *case()), turns, [], question, reported_inputs=[])
    if channels:
        packet["channel_scope"] = channels
    model = AsyncMock(return_value=json.dumps({
        "focus": "alternative", "blocks": [{"text": advice, "evidence_id": None}],
        **({"actions": _mock_declarations(advice)} if channels else {}),
    }))
    service = CaseMentorService(None, None, model_call=model, structured_grounding=True)
    service._claim_question = AsyncMock(return_value=(packet, None))
    service._finish_question = AsyncMock()
    return service, service.question(7, run_id, MentorQuestion(request_key="ask", question=question))


@pytest.mark.parametrize("restriction", [
    "Каналы только витрина и органические посты в Telegram.",
    "Каналы: только рассылка и ВКонтакте.",
    "Только органические посты в Telegram.",
    "Используйте исключительно листовки и Telegram.",
])
def test_channel_restriction_survives_lossy_intake_and_plan_roundtrip(restriction):
    node = _saved_node(f"Разработай стратегию. {restriction} Не придумывай данные.")
    limits = strategy_limits(node)
    assert limits["channel_scope"] == restriction
    assert "Не придумывай" not in json.dumps(limits, ensure_ascii=False)


@pytest.mark.parametrize(("advice", "blocked"), [
    ("Альтернативный подход: органически опубликовать предложение во ВКонтакте, если это бесплатно.", True),
    ("Запустите бесплатный опрос в VK.", True),
    ("Опубликуйте в Telegram, а также в VK.", True),
    ("Разместите анонс в Телеграме, во ВКонтакте и на витрине.", True),
    ("В VK разместите пост.", True),
    ("Во ВКонтакте тоже опубликуйте приглашение.", True),
    ("В VK не размещайте пост.", False),
    ("Не в VK размещайте анонс, а в Telegram.", False),
    ("Почему не стоит запускать рекламу в VK?", False),
    ("Опубликуйте в Telegram, а не в VK.", False),
    ("Разместите пост в Telegram, VK исключите.", False),
    ("Разместите пост в Telegram, в VK не публикуйте.", False),
    ("Не в VK разместите пост, а в Telegram.", False),
    ("Выложите пост в Инстаграме.", True),
    ("Не публикуйте во ВКонтакте. Используйте витрину.", False),
    ("VK не входит в доступные каналы. Разместите пост в Телеграме.", False),
    ("Используйте витрину для сравнения с VK.", False),
    ("Вместо VK опубликуйте в Telegram приглашение к витрине.", False),
])
def test_explaining_a_channel_does_not_authorize_recommending_it(advice, blocked):
    question = "Почему исключили платное продвижение в VK? Предложи альтернативу."
    service, operation = _service(
        question, advice, channels="Каналы только витрина и органические посты в Telegram.")
    if blocked:
        with pytest.raises(MentorAnswerRejected):
            asyncio.run(operation)
        assert service._finish_question.await_args.kwargs["rejected"] is True
    else:
        assert asyncio.run(operation).paragraphs == [advice]
    service.model_call.assert_awaited_once()
    wire = service.model_call.await_args.kwargs
    assert "channel_scope" in wire["instruction"]
    assert "витрина" in json.loads(wire["text"])["channel_scope"]


@pytest.mark.parametrize("previous", [None, "Теперь каналы только VK и витрина."])
def test_explicit_user_update_takes_precedence_over_original_restriction(previous):
    service, operation = _service(
        "Что сделать?" if previous else "Теперь каналы только VK и витрина. Что сделать?",
        "Опубликуйте пост в VK.", channels="Каналы только Telegram.", previous=previous)
    assert asyncio.run(operation).paragraphs == ["Опубликуйте пост в VK."]


@pytest.mark.parametrize("question", [
    "Откуда взят ориентир в 3 заказа? Как рассчитывается конверсия обращений в заказ?",
    "Какова формула конверсии обращений в покупки?",
])
def test_method_question_is_not_a_lookup_or_an_observed_result(question):
    prose = ("Цель не является прогнозом. Разделите число обращений с заказом на число обращений "
             "за тот же период и выразите долю в процентах. Без обращений показатель не определён.")
    service, operation = _service(question, prose)
    assert asyncio.run(operation).paragraphs == [prose]
    assert "denominator" in service.model_call.await_args.kwargs["instruction"]
    service.model_call.assert_awaited_once()
    service, operation = _service(question, "Ранее конверсия составила сорок процентов.")
    with pytest.raises(MentorAnswerRejected):
        asyncio.run(operation)


@pytest.mark.parametrize("text", [
    "Каналы только Telegram?",
    "Каналы только витрина и органические публикации.",
    "Каналы только VK и неупомянутая платформа.",
    "Каналы только Telegram. Каналы только VK.",
    "Мы обсуждали каналы только в Telegram.",
    "Используйте только текущие адреса клиентов.",
])
def test_unknown_or_ambiguous_channel_list_does_not_authorize_a_partial_gate(text):
    from app.marketing_copilot.channel_scope import explicit_channel_scope
    assert explicit_channel_scope(text) is None


def test_resource_report_stays_scoped_and_separate_from_numerical_evidence():
    from app.marketing_copilot.mentor import reported_strategy_inputs, structured_quantity_check
    from app.marketing_copilot.mentor_structured import qualitative_recovery_packet
    from app.marketing_copilot.strategy_evidence import ResourceQuote, StrategyEvidence

    text = "План на 5 недель. Бюджет 0 ₽. Каналы только витрина и Telegram."
    evidence = StrategyEvidence(
        budget=(ResourceQuote(source="Бюджет 0 ₽.", quantity="0 ₽"),),
        calendar_weeks=(ResourceQuote(source="План на 5 недель.", quantity="5 недель"),),
    ).resolve(text, None)
    node = _saved_node(text, evidence)
    limits = strategy_limits(node)
    assert "0 ₽" in limits["operating_limits"][0]
    assert not any("0 ₽" in value for value in reported_strategy_inputs(node))
    packet = context_packet(explanation("a" * 64, *case()), [], [], "Что делать?", reported_inputs=[])
    recovery = qualitative_recovery_packet({**packet, **limits}, quantity_check=structured_quantity_check)
    assert recovery["channel_scope"] == "Каналы только витрина и Telegram."
    assert "0 ₽" not in recovery["operating_limits"][0]


def test_factual_conversion_lookup_is_still_local():
    service, operation = _service("Какая конверсия?", "Не должно использоваться.")
    service._claim_question.return_value[0]["reported_inputs"] = ["Конверсия 21% за апрель."]
    assert "21% за апрель" in asyncio.run(operation).paragraphs[0]
    service.model_call.assert_not_awaited()
