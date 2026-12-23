"""Independent, offline boundary checks for B/E/J. No DB, generation or HTTP."""
import asyncio
import copy
from unittest.mock import AsyncMock

import pytest

from app.marketing_copilot.mentor import CaseMentorService, context_packet, explanation
from app.marketing_copilot.mentor_contracts import MentorAnswer, MentorQuestion, MentorTurn
from tests.test_case_mentor import case


@pytest.fixture(scope="module")
def strategy():
    return explanation("b" * 64, *case())


def answer(strategy, history, lookup, *, saved=()):
    turns = [MentorTurn(
        request_key=f"prior-{i}", question=text, answer=MentorAnswer(
            run_id=strategy.run_id, question=text, focus="evidence",
            paragraphs=["По моим подсчётам, бюджет 97000 ₽."],
        ),
    ) for i, text in enumerate(history)]
    snapshot = copy.deepcopy((strategy, turns))
    packet = context_packet(strategy, turns, [], lookup, reported_inputs=list(saved))
    model = AsyncMock(side_effect=AssertionError("Factual lookup unexpectedly dispatched"))
    service = CaseMentorService(None, None, model_call=model, structured_grounding=True)
    service._claim_question = AsyncMock(return_value=(packet, None))
    service._finish_question = AsyncMock()
    result = asyncio.run(service.question(7, strategy.run_id, MentorQuestion(request_key="lookup", question=lookup)))
    model.assert_not_awaited()
    service._finish_question.assert_awaited_once()
    assert service._finish_question.await_args.args[-1] == result
    assert (strategy, turns) == snapshot
    text = "\n".join(result.paragraphs)
    print(lookup, "=>", text)
    assert "97000" not in text
    return text


def test_b_correct_then_cancel_without_erasing_history(strategy):
    history = ["Бюджет рекламы 50000 ₽.", "География — Тверь.", "Исправляю: бюджет рекламы 20000 ₽.",
               "Аудитория — студенты."]
    revised = answer(strategy, history, "Какой бюджет рекламы?")
    cancelled = answer(strategy, [*history, "Отказываемся от платной рекламы."], "Какой бюджет рекламы?")
    assert "20000" in revised and "50000" not in revised and "уточните" not in revised.lower()
    assert "50000" not in cancelled and "20000" not in cancelled and cancelled.strip()


def test_b_cancel_after_reduction_and_restore_snapshot(strategy):
    history = ["Бюджет рекламы 50000 ₽.", "Исправляю: бюджет рекламы 20000 ₽.",
               "Отказываемся от платной рекламы.", "Продукт — доставка."]
    saved = ["Бюджет рекламы 50000 ₽."]
    current = answer(strategy, history, "Какой бюджет рекламы?", saved=saved)
    original = answer(strategy, history, "Какой бюджет рекламы в сохранённой стратегии?", saved=saved)
    assert "50000" in original and "20000" not in original
    assert "50000" not in current and "20000" not in current and current.strip()


def test_b_distinct_budget_not_cancelled(strategy):
    history = ["Бюджет аренды 33000 ₽.", "Бюджет рекламы 50000 ₽.", "Исправляю: бюджет рекламы 20000 ₽.",
               "Отказываемся от платной рекламы."]
    answer_text = answer(strategy, history, "Какой бюджет аренды?")
    assert "33000" in answer_text and "20000" not in answer_text and "50000" not in answer_text


def test_b_ambiguous_values_still_need_clarification(strategy):
    text = answer(strategy, [], "Какой бюджет рекламы?", saved=["Бюджет рекламы 20000 ₽.", "Бюджет рекламы 50000 ₽."])
    assert "уточни" in text.lower()


def test_e_duration_correction_survives_workload_update(strategy):
    history = ["Длительность стратегии 8 недель.", "Цель — повторные покупки.",
               "Исправляю: длительность стратегии 4 недели.", "Доступно 3 часа в неделю."]
    text = answer(strategy, history, "Какова длительность стратегии?")
    assert "4 недели" in text and "8 недель" not in text and "3 часа" not in text and "уточните" not in text.lower()


@pytest.mark.parametrize("nonfact", [
    "Например, бюджет 70000 ₽.",
    "Клиент сказал «Бюджет 70000 ₽».",
    "Допустим, бюджет 70000 ₽.",
    "А если бюджет 70000 ₽?",
    "Бюджет 70000 ₽?",
    "Представим, что бюджет 70000 ₽.",
], ids=["example", "citation", "hypothesis", "conditional_question", "question", "imagined"])
def test_j_do_not_promote_example_or_assistant(strategy, nonfact):
    history = ["Работаем онлайн.", "Бюджет 12000 ₽.", nonfact, "Продукт — курсы."]
    text = answer(strategy, history, "Какой бюджет?")
    assert "12000" in text and "70000" not in text and "уточните" not in text.lower()


@pytest.mark.parametrize("change", ["Исправляю: бюджет 20000 рублей.", "Поправка: бюджет 20000 ₽. Обнови данные."])
def test_normalized_revision_keeps_latest_evidence(strategy, change):
    text = answer(strategy, ["Бюджет 50000 ₽.", change], "Какой бюджет?")
    assert "20000" in text and "50000" not in text
def test_cancel_advertising_across_periods_keeps_quarterly_total(strategy):
    history = ["Общий бюджет 90000 ₽ в квартал.", "Бюджет рекламы 9000 ₽ в месяц.",
               "Отказываемся от платной рекламы."]
    assert "9000 ₽" not in answer(strategy, history, "Какой бюджет рекламы в месяц?")
    assert "90000" in answer(strategy, history, "Какой общий бюджет в квартал?")
    actual = answer(strategy, ["Бюджет 32000 ₽.", "У конкурента бюджет 51000 ₽."], "Какой бюджет?")
    assert "32000" in actual and "51000" not in actual
