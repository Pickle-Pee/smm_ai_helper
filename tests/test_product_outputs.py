"""Acceptance boundaries for the public task templates."""
from types import SimpleNamespace

import pytest

from app.marketing_copilot.contracts import IntentKind
from app.marketing_copilot.mentor import context_packet
from app.marketing_copilot.orchestrator_adapter import _copy_requirements
from app.marketing_copilot.presentation import module_presentation
from app.marketing_tools.calendar_plan import resolve_calendar
from app.module_execution.executors.common import ExecutorOutputError
from app.module_registry import ModuleId
from tests.test_copilot_application import run, service
from tests.test_module_executors import FakeModel, dispatch, facts_for_module, request

AD = "Напиши {} вариантов рекламных текстов для бренда «Мой проект» в VK Рекламе: заголовок до 40 символов и текст до 120 символов."
PLAN = "Составь контент-план для бренда «Мой проект» на 2 недели: дата, площадка, формат, тема и целевое действие."
ADS = [
    dict(headline="Учёба у окна", body="Возьмите конспекты и устройтесь за кофе в Астре.", cta=""),
    dict(headline="Встреча за кофе", body="Обсудите проект с коллегами за столиком у окна.", cta="Забронируйте столик."),
    dict(headline="Время для книги", body="Прихватите любимый роман в кофейню Астра.", cta="Выберите место."),
    dict(headline="Перерыв на прогулке", body="Загляните в Астру по дороге из парка.", cta=""),
    dict(headline="День с друзьями", body="Соберитесь за кофе у окна и поделитесь новостями.", cta="Напишите нам."),
]


def create(message, posts):
    req = request(ModuleId.CREATOR, facts=facts_for_module(ModuleId.CREATOR) + _copy_requirements(message))
    model = FakeModel(mutate=lambda raw, _: raw.update(post=posts))
    try:
        return module_presentation(dispatch(req, model))
    finally:
        assert len(model.calls) == 1


@pytest.mark.parametrize("count", range(1, 6))
def test_ad_fields_in_order(count):
    post = create(AD.format(count), ADS[:count])
    if count == 1:
        assert (post.headline, post.body, post.cta) == tuple(ADS[0].values())
    else:
        assert post.cta == ""
        blocks = post.body.split("\n\n")
        assert len(blocks) == count
        for index, (row, block) in enumerate(zip(ADS, blocks), 1):
            assert block == (f"Вариант {index}\nЗаголовок: {row['headline']}\nТекст: {row['body']}"
                             + (f"\nCTA: {row['cta']}" if row['cta'] else ""))


@pytest.mark.parametrize("bad", [
    ADS[1], ADS[:1], ADS[:4], ADS + ADS[:1], [dict(row, body="") for row in ADS],
    ADS[:4] + [ADS[0]], ADS[:4] + [dict(ADS[0], body=ADS[0]["body"] + "!!", headline="Другой")],
    ADS[:4] + [dict(ADS[-1], headline=" ")], ADS[:4] + [dict(ADS[-1], cta="Пишите! Звоните!")],
    ADS[:4] + [dict(ADS[-1], body="**Сегмент:** студенты")],
    ADS[:4] + [dict(ADS[-1], body="CTA: позвоните")],
    ADS[:4] + [dict(ADS[-1], body="я"*121)],
])
def test_bad_bundle_is_terminal(bad):
    with pytest.raises(ExecutorOutputError):
        create(AD.format(5), bad)


@pytest.mark.parametrize("h,b,ok", [(40, 120, True), (41, 120, False), (40, 121, False), (41, 57, False)])
def test_independent_fields(h, b, ok):
    row = dict(headline="А"*h, body="b"*b, cta="Заходите.")
    if ok:
        assert create(AD.format(1), [row]).body == row["body"]
    else:
        with pytest.raises(ExecutorOutputError):
            create(AD.format(1), [row])


@pytest.mark.parametrize("prefix", ["Кофе с собой!", "Tea\nand cake", "🫖", "е\u0301", "https://example.org/a"])
def test_code_points(prefix):
    body = prefix + "я" * (120 - len(prefix))
    row = dict(ADS[0], body=body, cta="Да")
    message = AD.format(1) + " CTA до 2 символов."
    assert create(message, [row]).body == body
    for change in (dict(body=body+"!"), dict(cta="Да!")):
        with pytest.raises(ExecutorOutputError):
            create(message, [{**row, **change}])


@pytest.mark.parametrize("kind", [IntentKind.MARKETING_STRATEGY, IntentKind.POST_GENERATION, IntentKind.CONVERSATION])
def test_publication_plan_is_not_free_chat(kind):
    result = run(service(kind), PLAN)
    assert result.decision.scenario_key == "strategy_builder_v1"
    assert resolve_calendar(PLAN).weeks == 2


def test_previous_split_is_not_erased_or_promoted():
    turn = SimpleNamespace(question="Бюджет 50 000 ₽. Как распределить?",
                           answer=SimpleNamespace(paragraphs=["Рекомендую 30 000 ₽ на рекламу и 20 000 ₽ на контент."]))
    packet = context_packet(SimpleNamespace(sections=[], run_id="a"), [turn], [], "А если первую часть уменьшить вдвое?")
    assert packet["dialogue"][0]["proposal"]["parts"] == [30000, 20000]
    assert packet["dialogue"][0]["proposal"]["authority"] == "model_recommendation"
    assert not packet["accepted_case"]


@pytest.mark.parametrize("value", [0, 6, 12])
def test_outside_ad_range_needs_input(value):
    from app.marketing_copilot.orchestrator_adapter import UnclearOutput
    with pytest.raises(UnclearOutput):
        _copy_requirements(AD.format(value))


@pytest.mark.parametrize("change", [
    {"body": "Добрый день!\nЗаходите."}, {"cta": "Позвоните и напишите."},
    {"body": "Позвоните! Запишитесь!"}, {"cta": "Звоните, пишите."},
])
def test_ambiguous_ad_fields_rejected(change):
    with pytest.raises(ExecutorOutputError):
        create(AD.format(2), [ADS[0], {**ADS[1], **change}])


def test_current_ad_count_not_example_or_previous_campaign():
    assert _copy_requirements(AD.format(5) + " Ранее было 2 объявления.")[0].value["ad_count"] == 5


def test_usp_count_scoped_to_the_requested_artifact():
    from app.marketing_copilot.orchestrator_adapter import OrchestratorAdapter
    from app.marketing_copilot.execution_policy import ExecutionPolicy
    from app.marketing_orchestrator import PlanningContext
    from tests.test_marketing_copilot import intent
    from tests.test_module_executors import fact

    from dataclasses import replace
    context = PlanningContext(known_facts=tuple(replace(f, module_relevance=frozenset({ModuleId.POSITIONING}))
                                               for f in facts_for_module(ModuleId.POSITIONING)))
    decision = ExecutionPolicy().decide(intent(IntentKind.POSITIONING), context)
    for artifact in ("сегмента", "гипотезы", "преимущества", "рекламных сообщения", "варианта позиционирования и УТП"):
        message = f"Предложи 3 {artifact} для бренда «Мой проект» с объяснением, на какой сегмент аудитории рассчитан каждый."
        _, scoped = OrchestratorAdapter().adapt(decision, context, message=message)
        counts = [f.value for f in scoped.project_context if f.label == "usp_count"]
        assert counts == ([3] if "УТП" in artifact else [])

    req = request(ModuleId.POSITIONING, facts=(*context.known_facts, fact("usp_count", 3)))
    with pytest.raises(ExecutorOutputError):
        dispatch(req)


@pytest.mark.parametrize("n", [1, 2, 3])
@pytest.mark.parametrize("case", ["course", "ceramics"])
def test_closed_positioning_produces_independent_proposals(n, case):
    import asyncio
    from tests.test_positioning_dynamic_review import SelectionModel, PositioningExecutor, invocation
    from tests.test_module_executors import fact

    req = request(ModuleId.POSITIONING, facts=(*invocation(case).context_packet.known_facts, fact("usp_count", n)))
    model = SelectionModel()
    result = asyncio.run(PositioningExecutor(model_call=model, support_selection_wire=True,
        strategy_selection=True, provider_schema_projection=True).execute(req))
    from tests.test_positioning_dynamic_review import run_review, verification_inputs
    rows = list(result.payload["outputs"])
    sources = verification_inputs(req)
    assert run_review(rows, sources)[0]["status"] == "verified"

    def veto(report, _):
        report["reviews"]["USP_directions"]["output_fulfilled"] = False

    assert run_review(rows, sources, veto)[0]["status"] != "verified"
    finding, = [f for f in module_presentation(result).findings if f.topic == "USP_directions"]
    assert finding.kind == "HYPOTHESIS"
    blocks = finding.text.split("\n\n")
    assert len({block.splitlines()[1] for block in blocks}) == n
    assert all("Сегмент: " in b and "Почему: " in b and "Позиционирование: " in b for b in blocks)


def test_requested_channels_must_drive_actions():
    from tests.test_strategy_answer_quality import generate
    task = "Составь двухканальную стратегию на 4 недели."
    channels = ["Публикации в сообществе: разместить пост о пилоте", "Рассылка партнёров: предложить контакт для записи"]
    with pytest.raises(ExecutorOutputError):
        generate(task, ["Подготовить форму для районного чата и страницы клуба.",
                        "Отправлять подтверждение записи.", "Остановить набор при заполнении мест."], channels=channels)


def test_calendar_projects_each_publication_and_rejects_missing_fields():
    from tests.test_strategy_answer_quality import generate
    from tests.test_strategy_horizon import compile_request
    from app.marketing_orchestrator.strategy import calendar_layout
    items = ["Понедельник / ВКонтакте / Пост / Выбор зерна / Запросить меню",
             "Вторник / ВКонтакте / Обзор / Способы заваривания / Выбрать напиток"]
    result, data = generate(PLAN, items)
    projected = module_presentation(result, calendar_layout=calendar_layout(compile_request(PLAN).context_packet))
    assert projected.roadmap.items == [f"Неделя {i}. {item}" for i, item in enumerate(items, 1)]
    assert data["publication_plan"]["per_week"] == 1
    for bad in ("Сравнить этапы воронки", items[1].rsplit(" / ", 1)[0], items[1].replace("Вторник", "Итоги")):
        with pytest.raises(ExecutorOutputError):
            generate(PLAN, [items[0], bad])
    frequent = PLAN + " По два поста в неделю. Только ВКонтакте."
    with pytest.raises(ExecutorOutputError):
        generate(frequent, items)
    extra = ["Пятница / ВКонтакте / Фото / Встреча гостей / Забронировать столик",
             "Среда / ВКонтакте / Фото / Весеннее меню / Написать нам"]
    rows = [a + "; " + b for a, b in zip(items, extra)]
    generate(frequent, rows)
    with pytest.raises(ExecutorOutputError):
        generate(frequent, [rows[0], rows[1].replace("ВКонтакте", "Телеграм")])
    literal = PLAN + " Обязательное CTA «Запишитесь сейчас»."
    with pytest.raises(ExecutorOutputError):
        generate(literal, items)
    generate(literal, [v.rsplit("/", 1)[0] + "/ Запишитесь сейчас" for v in items])


def test_exclude_previous_assignment_and_respect_opt_out():
    from app.marketing_copilot.orchestrator_adapter import UnclearOutput
    message = "Раньше было два объявления, теперь напиши пять рекламных объявлений."
    assert _copy_requirements(message)[0].value["ad_count"] == 5
    with pytest.raises(ExecutorOutputError):
        create(AD.format(5) + " Без CTA.", ADS)
    with pytest.raises(UnclearOutput):
        _copy_requirements("Напиши 3 рекламных объявления для двух аудиторий.")


@pytest.mark.parametrize("substitute", ["Сегмент", "Гипотеза", "Преимущество", "Рекламное сообщение"])
def test_other_artifacts_do_not_count_as_usps(substitute):
    from app.module_execution.executors.positioning import _validate_usps
    evidence = [SimpleNamespace(input_key=k, record=SimpleNamespace(evidence_id=k))
                for k in ("target_or_target_hypothesis", "product_truth")]
    block = f"Позиционирование: Первая проба\nУТП: {substitute} для родителей\nСегмент: родители\nПочему: удобно"
    with pytest.raises(ValueError, match="proposition"):
        _validate_usps([SimpleNamespace(output_name="USP_directions", text=block,
                        evidence_ids=[e.input_key for e in evidence])], 1, evidence)


@pytest.mark.parametrize("conflict", ["Выезды запрещены.", "Ноль выездов в неделю.",
                                      "Не более 3 выездов в неделю.", "На поездки ещё 8000 ₽.", "Не трать на поездки."])
def test_pilot_reserve_has_one_owner(conflict):
    from app.marketing_tools.strategy_resources import StrategyScheduleTerms, pilot_schedule
    budget = "Бюджет: 20 000 ₽ на 8 недель."
    message = budget + "\nПилот. Не более двух выездов в неделю. Не более 2 выездов в неделю."
    terms = StrategyScheduleTerms(pilot_weeks=8, pilot_channels=2)
    result, note = pilot_schedule(message, [budget], terms)
    assert result.spending_limit == "10000" and "только раз" in note
    assert pilot_schedule(message, [budget], result) == (result, None)
    with pytest.raises(ValueError):
        pilot_schedule(message + " " + conflict, [budget], terms)
