"""Negative controls at the generation boundary, with no external model."""
import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from app.marketing_copilot.mentor import CaseMentorService, MentorAnswerRejected, context_packet, explanation
from app.marketing_copilot.mentor_contracts import MentorQuestion
from app.module_execution import ModuleExecutionRequest
from app.module_execution.executors.common import ExecutorOutputError
from app.module_execution.executors.virtual_cmo import VirtualCMOExecutor
from tests.test_case_mentor import case
from tests.test_strategy_builder import StrategyModel
from tests.test_strategy_horizon import compile_request

PERIOD = "Составь план на две недели по неделям."
ACTIONS = ["Разметить форму записи", "Опубликовать приглашение", "Проверить качество обращений"]


def generate(task, items, *, priorities=None, summary=None, channels=None):
    node = compile_request(task)
    req = ModuleExecutionRequest(execution_id="offline", module_id=node.module_id, objective=node.objective,
        expected_outputs=node.expected_outputs, context_packet=node.context_packet)
    model = StrategyModel()

    def change(raw, data):
        for row in raw["outputs"]:
            if row["output_name"] == "roadmap":
                row["items"] = items
                if summary:
                    row["text"] = summary
            if row["output_name"] == "resource_priorities" and channels:
                row["items"] = channels
            if row["output_name"] == "strategic_priorities" and priorities:
                row["items"] = priorities

    model.change = change
    result = asyncio.run(VirtualCMOExecutor(model_call=model).execute(req))
    return result, json.loads(model.calls[0]["text"])


@pytest.mark.parametrize("task,items", [
    (PERIOD, ["Разметить форму.", "Разметить форму!"]),
    (PERIOD, ["Опубликовать пост. Измерение — обращения.", "Опубликовать пост. Измерение — клики."]),
    (PERIOD, ["Подготовка", "Анализ"]),
    (PERIOD, ["Уточнить каналы", "Заполнить позже"]),
    ("План на 4 недели по дням.", [*ACTIONS, "Разобрать потери"]),
    ("Стратегия на квартал.", ACTIONS[:1]),
    ("Составь план на месяц.", ACTIONS[:2]),
])
def test_deficient_plan_is_not_accepted(task, items):
    with pytest.raises(ExecutorOutputError):
        generate(task, items)


@pytest.mark.parametrize("task", ["Предложи стратегию и два сегмента.", "Дай три гипотезы позиционирования."])
def test_one_placeholder_is_not_the_requested_set(task):
    with pytest.raises(ExecutorOutputError):
        generate(task, ACTIONS, priorities=["Определить аудиторию"])


def test_daily_plan_reaches_public_projection_without_fabricated_days():
    from app.marketing_copilot.presentation import module_presentation
    from app.marketing_orchestrator.strategy import calendar_layout
    task = "Разработай план на 9 дней по дням."
    items = ["Уточнить оффер;Выбрать площадку;Разметить ссылки;Проверить форму;Подготовить текст;"
             "Опубликовать анонс;Собрать вопросы", "Сверить отклик;Решить судьбу теста"]
    result, data = generate(task, items)
    layout = calendar_layout(compile_request(task).context_packet)
    assert data["calendar_detail"] == "daily"
    published = module_presentation(result, calendar_layout=layout)
    assert "\n".join(published.roadmap.items).splitlines() == [
        f"День {i}. {item}" for i, item in enumerate(";".join(items).split(";"), 1)]


def ask(question, response):
    run_id = "a" * 64
    packet = context_packet(explanation(run_id, *case()), [], [], question,
                            reported_inputs=["Заказы от 50 единиц."])
    model = AsyncMock(return_value=json.dumps({"focus": "alternative", "blocks": [
        {"text": response, "evidence_id": None}]}))
    service = CaseMentorService(None, None, model_call=model, structured_grounding=True)
    service._claim_question = AsyncMock(return_value=(packet, None))
    service._finish_question = AsyncMock()
    answer = asyncio.run(service.question(7, run_id, MentorQuestion(request_key="new", question=question)))
    model.assert_awaited_once()
    return answer.paragraphs


def test_update_comparison_is_not_a_fact_lookup():
    question = ("Есть две обезличенные записи: поставщик А берёт заказы от 100 единиц, "
                "о поставщике Б известен только регион. Обнови сравнение без заполнения неизвестных полей.")
    reply = "Сравните нижний порог заказа с условиями поставщика А. У поставщика Б минимум неизвестен."
    text = "\n".join(ask(question, reply))
    assert reply in text and "100 единиц" in text and "Обнови сравнение" not in text


@pytest.mark.parametrize("question", [
    "Какой бюджет на рекламу теперь нужен?", "Как изменить бюджет при отказе от рекламы?", "Какие каналы оставить, если бюджет сократился?",
    "Какой срок выбрать при нехватке времени?", "Почему выбран этот канал?",
    "Измени стратегию для другой аудитории.", "Сравни варианты при ограниченном бюджете.",
])
def test_decision_is_not_a_metric_lookup(question):
    assert "Сопоставьте доступные ресурсы." in ask(question, "Сопоставьте доступные ресурсы.")


def test_copying_the_previous_decision_is_not_an_explanation():
    previous = explanation("a" * 64, *case()).sections[0].paragraphs[0]
    with pytest.raises(MentorAnswerRejected):
        ask("Почему выбран этот путь?", previous)

def test_creator_gets_the_public_task_even_when_interpretation_lost_it():
    from app.marketing_copilot.orchestrator_adapter import OrchestratorAdapter
    from app.marketing_copilot.execution_policy import ExecutionPolicy
    from app.marketing_copilot.contracts import IntentKind
    from app.marketing_orchestrator import MarketingOrchestratorPlanner
    from tests.test_marketing_copilot import intent
    from tests.test_strategy_builder import strategy_context

    task = ("Предложи позиционирование и план на месяц. Напиши одно вступительное сообщение "
            "и проверь загрузку календаря.")
    context = strategy_context()
    proposal = intent(IntentKind.MARKETING_STRATEGY, requested_output="План на месяц")
    decision = ExecutionPolicy().decide(proposal, context, message=task)
    meaning, resolved = OrchestratorAdapter().adapt(decision, context, message=task)
    nodes = MarketingOrchestratorPlanner().plan(meaning, resolved).nodes
    objective = next(node for node in nodes if node.node_id == "creator").objective
    assert "вступительное сообщение" in objective
    assert "план" not in objective.lower() and "проверь" not in objective.lower()


@pytest.mark.parametrize("bad", [
    "Целевая аудитория: жители района. Приходите в салон.",
    "Сегмент — жители района. Приходите в салон.",
    "Подготовить публикацию для дневных записей.",
    "Загляните в салон!",
])
def test_creator_rejects_internal_tasks_labels_and_punctuation_clones(bad):
    from tests.test_module_executors import FakeModel, dispatch, fact, request
    from app.marketing_orchestrator.strategy import POST_VARIANT_COUNT
    from app.module_registry import ModuleId

    facts = (fact("product", "Салон"), fact("target_or_target_hypothesis", "Жители района"),
             fact("message", "Запись"), fact("asset_format", "text_post"), fact(POST_VARIANT_COUNT, 2))
    req = request(ModuleId.CREATOR, facts=facts)
    model = FakeModel(lambda raw, _: raw["post"].update(body=[bad, "Загляните в салон."]))
    with pytest.raises(ExecutorOutputError):
        dispatch(req, model)
    assert len(model.calls) == 1


@pytest.mark.parametrize("question", ["Почему выбран этот путь?", "Не согласен с этим каналом. Что предложишь взамен?"])
def test_wrapped_quote_does_not_answer_an_objection(question):
    previous = explanation("a" * 64, *case()).sections[0].paragraphs[0]
    with pytest.raises(MentorAnswerRejected):
        ask(question, f"«{previous.upper()}»")


def test_update_comparison_keeps_both_thresholds():
    question = "Поставщик А принимает заказы от 100 единиц, о Б данных нет. Обнови сравнение."
    reply = "Собственный порог ниже заявленного у А. Условия Б неизвестны."
    text = " ".join(ask(question, reply))
    assert reply in text and "100 единиц" in text and "50 единиц" in text


@pytest.mark.parametrize("items", [
    ["Опубликовать пост. Измерение – переходы.", "Опубликовать пост. Измерение – заявки."],
    ["Пока неизвестно", "Пока непонятно"],
])
def test_empty_or_repeated_actions_without_a_period(items):
    with pytest.raises(ExecutorOutputError):
        generate("Предложи стратегию продвижения.", items)


@pytest.mark.parametrize("task,size,first,last", [
    ("Составь план на 30 дней по неделям.", 5, "Дни 1–7", "Дни 29–30"),
    ("Составь план на 8 недель.", 3, "Недели 1–2", "Недели 6–8"),
])
def test_previous_reader_gets_complete_periods_without_new_layout(task, size, first, last):
    from app.marketing_copilot.presentation import module_presentation
    from app.marketing_orchestrator.strategy import CALENDAR_WEEKS
    result, _ = generate(task, (ACTIONS + ["Проверить спрос", "Обновить предложение"])[:size])
    packet = compile_request(task).context_packet
    legacy = next((f.value for f in packet.known_facts if f.label == CALENDAR_WEEKS), None)
    projected = module_presentation(result, calendar_weeks=legacy)
    assert first in projected.roadmap.items[0] and last in projected.roadmap.items[-1]


@pytest.mark.parametrize("message", [
    "Дай не три поста, а только план публикаций.",
    "Предложи способ сравнить три поста, которые мы уже выпустили.",
    "Подготовь отчёт про три публикации за прошлый месяц.",
])
def test_post_mentions_do_not_create_copy(message):
    from app.marketing_orchestrator.strategy import public_copy_task, explicit_creator_deliverables
    assert not public_copy_task(message)
    assert explicit_creator_deliverables(message) == (False, None, None)


@pytest.mark.parametrize("task", [
    "пост и укажи время работы в конце.",
    "пост. Без скидок. Призыв к действию — «Заказать звонок».",
    "один пост с призывом «Сколько это стоит? Напишите нам».",
    "одно вступительное сообщение и предложи читателю выбрать время.",
])
def test_public_task_retains_conditions(task):
    from app.marketing_orchestrator.strategy import public_copy_task
    assert task.rstrip(".") in public_copy_task("Предложи стратегию. Напиши " + task)


def test_table_comparison_has_analysis_without_format_instructions_in_evidence():
    question = ("Поставщик А принимает заказы от 100 единиц, о Б известен только регион. "
                "Обнови сравнение без заполнения неизвестных полей. Ответь только таблицей.")
    reply = "Собственный порог ниже заявленного у А. Условия Б неизвестны."
    text = " ".join(ask(question, reply))
    assert reply in text and "100 единиц" in text and "50 единиц" in text
    assert "Обнови сравнение" not in text and "Ответь только" not in text


def test_a_mixed_request_cannot_be_filled_with_only_hypotheses():
    with pytest.raises(ExecutorOutputError):
        generate("Предложи два сегмента и три гипотезы позиционирования.", ACTIONS, priorities=ACTIONS)


@pytest.mark.parametrize("months", [3, 4, 5, 6, 8, 12])
def test_monthly_actions_fit_legacy_nonweekly_strategy(months):
    from app.marketing_copilot.presentation import module_presentation
    from app.marketing_orchestrator.strategy import calendar_layout
    task = f"План на {months} месяцев."
    actions = ACTIONS + ["Разобрать потери", "Пересмотреть канал", "Подготовить видео", "Опросить клиентов",
                         "Уточнить предложение", "Обновить анонс", "Проверить форму", "Сравнить оплаты",
                         "Пересмотреть расходы"]
    result, data = generate(task, actions[:months])
    assert data["roadmap_rows"] == months
    legacy = module_presentation(result)
    current = module_presentation(result, calendar_layout=calendar_layout(compile_request(task).context_packet))
    assert current.roadmap == legacy.roadmap
    assert len(legacy.roadmap.items) <= 3
    assert "\n".join(legacy.roadmap.items).splitlines() == [
        f"Месяц {i}. {item}" for i, item in enumerate(actions[:months], 1)]


@pytest.mark.parametrize("heading", [
    "Неделя первая — ", "Вторая неделя. ", "Week one: ", "Месяц четвёртый — ",
    "Старт. Неделя первая — ", "**Неделя первая** — ", "• Неделя первая — ",
])
@pytest.mark.parametrize("in_summary", [True, False])
def test_server_calendar_disallows_competing_model_labels(heading, in_summary):
    items = list(ACTIONS)
    if not in_summary:
        items[1] = heading + items[1]
    with pytest.raises(ExecutorOutputError):
        generate("Разработай стратегию продвижения моего бренда на 3 месяца.", items,
                 summary=heading + "Зафиксировать долю визитов." if in_summary else None)


def test_monthly_actions_can_include_weekly_checks():
    generate("План на три месяца.", [*ACTIONS[:2], "Сверять оплаты каждую неделю"])


@pytest.mark.parametrize("task", [
    "Составь двухканальную стратегию на 4 недели, рассчитай ступени базовой воронки.",
    "Предложи отдельные сообщения для двух аудиторий и экономный пилот двух каналов.",
    "Подготовьте пилот для двух каналов.",
])
def test_channel_count_survives_missing_strategy_evidence(task):
    channels = ["Районный чат: опубликовать приглашение для родителей",
                "Страница клуба: показать расписание занятий семьям"]
    for incomplete in (channels[:1], channels[:1] * 2):
        with pytest.raises(ExecutorOutputError):
            generate(task, ACTIONS, channels=incomplete)
    with pytest.raises(ExecutorOutputError):
        generate(task, ACTIONS, channels=channels)
    _, data = generate(task, ["Районный чат: пригласить семьи", "Страница клуба: опубликовать график",
                              "Проверить качество обращений"], channels=channels)
    assert data["requested_pilot_channel_count"] == 2


@pytest.mark.parametrize("task,count", [
    ("Предложи трёхканальную стратегию.", 3),
    ("Составь план на два канала.", 2),
    ("Предложи стратегию на три канала.", 3),
    ("Разработай двухканальную стратегию.", 2),
    ("Составь план, пилот двух каналов уже завершён.", None),
    ("Составь план. История — пилот двух каналов.", None),
    ("Не предлагай пилот двух каналов. Дай план.", None),
    ("Предложи оценку прошлого пилота двух каналов.", None),
    ("Дай план и сравни два канала.", None),
    ("Составь план без пилота двух каналов.", None),
])
def test_only_requested_channels_are_counted(task, count):
    from app.marketing_orchestrator.strategy import strategy_operating_schedule
    terms = strategy_operating_schedule(compile_request(task).context_packet)
    assert (terms.pilot_channels if terms else None) == count


def test_reserve_does_not_count_as_a_channel():
    with pytest.raises(ExecutorOutputError):
        generate("Дай пилот двух каналов.", ACTIONS, channels=[
            "Районный чат: пригласить семьи на показ", "Резерв: отложить деньги на будущее"])
