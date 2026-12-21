"""Reproduce the resource parser's blind spots with independent current-plan requests."""
import asyncio
import json
from decimal import Decimal

import pytest

from app.marketing_copilot.context_projection import InterpretedRequest
from app.marketing_copilot.contracts import CopilotContractError, IntentKind, MarketingIntent
from app.marketing_copilot.interpreter import MarketingIntentInterpreter
from app.marketing_copilot.strategy_evidence import ResourceQuote, StrategyDeliverable, StrategyEvidence
from app.marketing_tools.strategy_resources import StrategyResources, named_spending_uses, proposed_allocations, proposed_weekly_time


HISTORY = "Прошлый месяц по одному платному каналу: 24 000 ₽ расходов и 40 записей, из них 30 состоявшихся визитов."


def quote(source, quantity):
    return (ResourceQuote(source=source, quantity=quantity),)


PARAPHRASES = [
    ("На предстоящий месяц можем выделить шестьдесят тысяч рублей.",
     "шестьдесят тысяч рублей", "budget", (Decimal("60000"), "₽")),
    ("Потолок на продвижение — 60\u202f000 RUB.", "60\u202f000 RUB", "budget", (Decimal("60000"), "₽")),
    ("We can use EUR 600.50 for this promotion.", "EUR 600.50", "budget", (Decimal("600.50"), "EUR")),
    ("Set aside no more than US$ 1,200.50.", "US$ 1,200.50", "budget", (Decimal("1200.50"), "USD")),
    ("В этот раз до 60 тыс. руб. на рекламу.", "до 60 тыс. руб.", "budget", (Decimal("60000"), "₽")),
    ("Работать над каналом могу три часа каждую неделю.", "три часа каждую неделю", "weekly_hours", Decimal("3")),
    ("Подготовку ограничим 2,5 ч/нед.", "2,5 ч/нед.", "weekly_hours", Decimal("2.5")),
    ("I have 3h/week for this project.", "3h/week", "weekly_hours", Decimal("3")),
    ("В расписании после переноса будет двадцать свободных окон.", "двадцать свободных окон", "booking_capacity", 20),
    ("There are twenty-one free appointment slots.", "twenty-one free appointment slots", "booking_capacity", 21),
    ("В неделю потянем не более двух выездов в неделю.", "не более двух выездов в неделю", "weekly_visits", 2),
    ("Keep it to two on-site visits each week.", "two on-site visits each week", "weekly_visits", 2),
    ("Две бригады, максимум 6 выездов на замер в неделю.", "6 выездов на замер в неделю", "weekly_visits", 6),
    ("Оформи календарь действий на восемь недель.", "восемь недель", "calendar_weeks", 8),
    ("Составь 4-недельный органический план.", "4-недельный", "calendar_weeks", 4),
    ("Run the pilot for six weeks.", "six weeks", "pilot_weeks", 6),
    ("На платное продвижение утверждено 0 ₽.", "0 ₽", "budget", (Decimal("0"), "₽")),
]


@pytest.mark.parametrize(("source", "quantity", "field", "expected"), PARAPHRASES)
@pytest.mark.parametrize("position", ("before", "after"))
def test_resource_paraphrases_ignore_paragraph_order(source, quantity, field, expected, position):
    request = "Подготовь план для студии керамики. Сравнение прошлого периода:"
    paragraphs = (source, request, HISTORY) if position == "before" else (request, HISTORY, source)
    evidence = StrategyEvidence(**{field: quote(source, quantity)})
    result = evidence.resolve("\n\n".join(paragraphs), HISTORY)
    assert not result.missing
    assert result.resources == StrategyResources(**{field: expected})


def test_multiple_current_resources_keep_history_and_forecast_separate():
    budget = "На следующий цикл выделено шестьдесят тысяч рублей."
    time = "Работаем три часа каждую неделю."
    windows = "Осталось двадцать свободных окон."
    duration = "Разложи работу на восемь недель."
    evidence = StrategyEvidence(
        budget=quote(budget, "шестьдесят тысяч рублей"), weekly_hours=quote(time, "три часа каждую неделю"),
        booking_capacity=quote(windows, "двадцать свободных окон"), calendar_weeks=quote(duration, "восемь недель"),
    )
    result = evidence.resolve("\n".join((HISTORY, time, duration, windows, budget)), HISTORY)
    report = " ".join(result.report(HISTORY))
    for expected in ("60000 ₽", "12000 ₽", "48000 ₽", "600 ₽", "24 ч", "Свободные окна — 20"):
        assert expected in report
    assert "не прогнозирует" in report
    assert "12000" not in " ".join(result.report(HISTORY.replace("₽", "USD")))


@pytest.mark.parametrize(("message", "history", "count"), [
    ("Ограничения: В календаре 6 слотов. Платного бюджета нет.", None, 6),
    ("The calendar has 6 available slots.", None, 6),
    ("В календаре 6 слотов. Доступно 5 окон.", None, None),
    ("В календаре 5–6 слотов.", None, None),
    ("В календаре 6 слотов?", None, None),
    ("Условия конкурента: В календаре 6 слотов.", None, None),
    ("В календаре 6 слотов.", "В календаре 6 слотов.", None),
    ("В прошлом месяце. В календаре 8 слотов.\nВ расписании 6 слотов.", "В календаре 8 слотов.", 6),
])
def test_unambiguous_current_booking_count_recovers_missing_provider_quote(message, history, count):
    resolved = StrategyEvidence(ambiguities=("booking_capacity",)).resolve(message, history)
    assert resolved.resources.booking_capacity == count
    assert resolved.missing == (("booking_capacity",) if count is None else ())


@pytest.mark.parametrize(("source", "quantity", "field"), [
    ("Выделено 400 долларов либо 500.", "400 долларов либо 500", "budget"),
    ("Бюджет на запуск 60 тысяч.", "60 тысяч", "budget"),
    ("Хватит 3–5 часов в неделю.", "5 часов в неделю", "weekly_hours"),
    ("Хватит от трёх до пяти часов в неделю.", "от трёх до пяти часов в неделю", "weekly_hours"),
    ("Лимит -5 часов в неделю указан ошибочно.", "5 часов в неделю", "weekly_hours"),
    ("Прошу календарь на 14 недель.", "14 недель", "calendar_weeks"),
])
def test_unresolved_limit_requests_concrete_clarification(source, quantity, field):
    result = StrategyEvidence(**{field: quote(source, quantity)}).resolve(source, None)
    assert result.missing == (field,)
    assert len(result.questions) == 1
    assert getattr(result.resources, field) is None


def test_conflicting_values_are_not_replaced_with_history_or_other_possible_values():
    current = "На этот пилот выделено 60000 ₽."
    other = "Для того же пилота подтверждено 35000 ₽."
    evidence = StrategyEvidence(budget=(*quote(current, "60000 ₽"), *quote(other, "35000 ₽")))
    result = evidence.resolve("\n".join((current, HISTORY, other)), HISTORY)
    assert result.missing == ("budget",)
    assert not result.report(HISTORY)
    source = "24 000 ₽ расходов и 40 записей"
    result = StrategyEvidence(budget=quote(source, "24 000 ₽")).resolve(HISTORY, HISTORY)
    assert not result.missing
    assert not result.report(HISTORY)


def test_untrusted_or_truncated_quantity_never_enters_a_plan():
    source = "Выделено 1250 EUR."
    with pytest.raises(CopilotContractError):
        StrategyEvidence(budget=quote(source, "250 EUR")).resolve(source, None)
    with pytest.raises(CopilotContractError):
        StrategyEvidence(budget=quote("Выделено 300 EUR.", "300 EUR")).resolve(source, None)
    grounded = StrategyEvidence(budget=quote(source, "250 EUR")).grounded(source)
    assert grounded.budget == ()
    assert grounded.resolve(source, None).missing == ("budget",)


def test_unfunded_paid_promotion_is_zero_without_asserting_a_currency():
    source = "Платного бюджета нет. На контент есть три часа каждую неделю."
    evidence = StrategyEvidence(budget=quote(source, "Платного бюджета нет"),
        weekly_hours=quote(source, "три часа каждую неделю"))
    result = evidence.resolve(source, None)
    assert not result.missing
    assert result.resources.budget == (Decimal(0), None)
    assert result.report(None)[0] == "Платный бюджет отсутствует."
    assert result.schedule(None, ("channel_pilot",)).spending_limit is None


def test_same_weekly_hours_in_the_resource_statement_and_the_plan_request():
    budget = "На контент есть 3 часа специалиста в неделю."
    plan = "Предложи органический план на 8 недель при 3 часах в неделю."
    proof = StrategyEvidence(
        weekly_hours=(*quote(budget, "3 часа специалиста в неделю"), *quote(plan, "3 часах в неделю")),
        calendar_weeks=quote(plan, "8 недель"),
    )
    result = proof.resolve(budget + "\n" + plan, None)
    assert result.missing == ()
    assert result.resources.weekly_hours == Decimal(3)
    assert "Всего не более 24 ч" in " ".join(result.report(None))


@pytest.mark.parametrize(("message", "expected"), [
    ("Предложи органический план на 8 недель при 3 часах в неделю.", 8),
    ("Цель — получить результат за 8 недель.", None),
    ("Предложи план на 8 недель или 10 недель.", None),
    ("Предложи план на 8 недель. Подготовь календарь на 6 недель.", None),
])
def test_calendar_source_punctuation_recovery_requires_one_literal_plan_request(message, expected):
    proof = StrategyEvidence(calendar_weeks=quote("Предложи органический план на 8 недель.", "8 недель"))
    result = proof.grounded(message, calendar_horizon="8 недель").resolve(message, None)
    assert result.resources.calendar_weeks == expected
    assert result.missing == (() if expected else ("calendar_weeks",))


def test_pilot_period_in_current_budget_wins_over_historical_pilot_excerpt():
    history = "Пилот за 6 недель: 12 запросов, 6 оценок стоимости, 3 оплаченных заказа."
    budget = "На ближайший пилот выделено 20000 ₽ на восемь недель."
    channels = "Выбери два канала продвижения для пилота."
    evidence = StrategyEvidence(budget=quote(budget, "20000 ₽"), pilot_weeks=quote(history, "6 недель"),
        deliverables=(StrategyDeliverable(kind="channel_pilot", source=channels, count="два канала"),))
    result = evidence.resolve("\n".join((history, budget, channels)), history)
    assert not result.missing
    assert result.resources.pilot_weeks == 8
    assert result.schedule(history, ("channel_pilot",)).pilot_weeks == 8


def test_current_budget_window_can_anchor_a_calendar_when_no_other_calendar_was_supplied():
    budget = "На продвижение утверждено 9000 ₽ на пять недель."
    calendar = "Подготовь календарь на четыре недели."
    report = StrategyEvidence(budget=quote(budget, "9000 ₽")).resolve(budget, None)
    assert report.resources.calendar_weeks == 5
    explicit = StrategyEvidence(budget=quote(budget, "9000 ₽"),
        calendar_weeks=quote(calendar, "четыре недели")).resolve(" ".join((budget, calendar)), None)
    assert explicit.resources.calendar_weeks == 4
    assert StrategyEvidence(budget=quote(budget, "9000 ₽")).resolve(budget, budget).resources.calendar_weeks is None


def test_interpreter_uses_one_call_and_preserves_legacy_persisted_contract():
    source = "Выбери каналы и предложи бюджет теста. Лимит составляет 1200 EUR."
    intent = MarketingIntent(kind=IntentKind.MARKETING_STRATEGY, requested_output="Channel pilot",
        decision_goal="Select channels", business_goal="Get requests", subject="Studio",
        external_evidence_required=False, deterministic_calculation_required=False,
        provided_urls=(), source_references=(), constraints=(), confidence=0.9, ambiguous=False)
    calls = []

    async def model_call(**kwargs):
        calls.append(kwargs)
        return json.dumps({
            "intent": intent.model_dump(mode="json"), "projection": {},
            "strategy": {"budget": [{"source": "Лимит составляет 1200 EUR.", "quantity": "1200 EUR"}],
                         "deliverables": [{"kind": "channel_pilot", "source": "Выбери каналы"}]},
        })

    parsed = asyncio.run(MarketingIntentInterpreter(model_call).interpret_request(source))
    assert len(calls) == 1 and calls[0]["text"] == source
    assert "strategy" in calls[0]["response_schema"]["properties"]
    assert "This does not establish existing_proof" in calls[0]["instruction"]
    assert "service statement as product_truth" in calls[0]["instruction"]
    assert "seats" in calls[0]["instruction"] and "staff" in calls[0]["instruction"]
    assert parsed.strategy.resolve(source, None).resources.budget == (Decimal("1200"), "EUR")
    legacy = InterpretedRequest.model_validate_json(json.dumps({"intent": intent.model_dump(mode="json"), "projection": {"facts": []}}))
    assert legacy.strategy is None
    assert "strategy" not in legacy.model_dump(mode="json")


def test_proposed_spend_and_weekly_split_fit_confirmed_limits_with_exact_rounding():
    amount = "На продвижение утверждено EUR 301.01."
    time = "Работаем 2,35 часа в неделю."
    channels = "Выбери два канала привлечения."
    evidence = StrategyEvidence(
        budget=quote(amount, "EUR 301.01"), weekly_hours=quote(time, "2,35 часа в неделю"),
        deliverables=(StrategyDeliverable(kind="channel_pilot", source=channels, count="два канала"),),
    )
    requirements = ("channel_pilot", "weekly_schedule")
    resolution = evidence.resolve(" ".join((amount, time, channels)), None)
    schedule = resolution.schedule(None, requirements)
    assert schedule.spending_limit == "150.5"
    assert schedule.pilot_channels == 2
    result, = proposed_allocations(schedule, ("Рассылка", "Партнёрский эфир"))
    assert "75.25 EUR" in result and result.count("75.25 EUR") == 2
    assert "1.76 ч" in proposed_weekly_time(schedule) and "0.59 ч" in proposed_weekly_time(schedule)
    assert not proposed_allocations(schedule, ("Один канал",))
    owner_split = "В рассылку разрешено вложить только 20%."
    evidence = evidence.model_copy(update={"fixed_allocations": (owner_split,)})
    schedule = evidence.resolve(" ".join((amount, time, channels, owner_split)), None).schedule(None, requirements)
    assert not proposed_allocations(schedule, ("Рассылка", "Партнёрский эфир"))


def test_unspent_reserve_is_not_a_named_spend_use():
    assert named_spending_uses(("Партнёрская рассылка: подготовить первый тест предложения",
                                "Резерв: использовать после оценки первичных откликов")) == ("Партнёрская рассылка",)


@pytest.mark.parametrize(("word", "count"), [("двухканальный", 2), ("трёхканальную", 3), ("4-канальную", 4)])
def test_channel_pilot_reads_a_literal_compound_channel_count(word, count):
    request = f"Подготовь {word} пилот для небольшой мастерской."
    evidence = StrategyEvidence(
        deliverables=(StrategyDeliverable(kind="channel_pilot", source=request, count=word),),
    )
    grounded = evidence.grounded(request).resolve(request, None)
    assert grounded.missing == ()
    assert grounded.schedule(None, {"channel_pilot"}).pilot_channels == count

    invented = evidence.model_copy(update={"deliverables": (
        StrategyDeliverable(kind="channel_pilot", source=request, count="два канала"),
    )})
    checked = invented.grounded(request).resolve(request, None)
    assert checked.missing == ("pilot_channels",)
    assert checked.schedule(None, {"channel_pilot"}).pilot_channels is None


def test_periods_are_preserved_without_converting_calendar_months_to_week_totals():
    source = "Бюджет 500 EUR в месяц. Свободно 9 окон на месяц. Составь план на 7 недель."
    result = StrategyEvidence(budget=quote(source, "500 EUR в месяц"),
        booking_capacity=quote(source, "9 окон на месяц"),
        calendar_weeks=quote(source, "7 недель")).resolve(source, None)
    assert not result.missing
    report = " ".join(result.report(None))
    assert "500 EUR в месяц" in report and "9 в месяц" in report
    assert result.resources.calendar_weeks == 7
    assert result.schedule(None, ("budget_allocation",)).spending_limit is None


def test_included_reserve_and_capacity_with_explicit_total_are_not_conflicting_limits():
    budget = "Бюджет на весь срок 9000 рублей, включая резерв 2000."
    capacity = "Не больше 3 свободных мест за неделю, 15 окон за весь период."
    terms = "План на 5 недель."
    evidence = StrategyEvidence(
        budget=(*quote(budget, "9000 рублей"), *quote(budget, "2000")),
        booking_capacity=(*quote(capacity, "Не больше 3 свободных мест за неделю"), *quote(capacity, "15 окон")),
        calendar_weeks=quote(terms, "5 недель"))
    result = evidence.resolve(" ".join((terms, budget, capacity)), None)
    assert not result.missing
    report = " ".join(result.report(None))
    assert all(value in report for value in ("9000 ₽", "2000 ₽", "3 в неделю", "15"))
    assert result.fixed_split
    assert result.schedule(None, ("budget_allocation",)).spending_limit is None


@pytest.mark.parametrize("quantity", ["0 ₽", "Платного бюджета нет"])
def test_explicit_zero_is_preserved_and_requests_no_paid_spending(quantity):
    result = StrategyEvidence(budget=quote(quantity, quantity)).resolve(quantity, None)
    assert result.resources.budget[0] == 0
    assert result.schedule(None, ("budget_allocation",)).spending_limit is None
    assert result.report(None)
    assert StrategyEvidence().resolve("Составь план", None).report(None) == ()


def test_period_does_not_authorize_ambiguous_budgets_or_historical_limits():
    source = "Бюджет 500 EUR в месяц или 900 EUR в месяц."
    evidence = StrategyEvidence(budget=(*quote(source, "500 EUR в месяц"), *quote(source, "900 EUR в месяц")))
    assert evidence.resolve(source, None).missing == ("budget",)
    assert not evidence.resolve(source, source).report(source)


def test_zero_budget_never_instructs_cmo_to_create_paid_stages():
    from app.marketing_copilot.orchestrator_adapter import OrchestratorAdapter
    from app.marketing_copilot.execution_policy import ExecutionPolicy
    from app.marketing_orchestrator import PlanningContext
    from tests.test_marketing_copilot import intent

    text = "План на 5 недель. Бюджет 0 ₽. Распредели бюджет."
    resolution = StrategyEvidence(budget=quote(text, "0 ₽"), calendar_weeks=quote(text, "5 недель"),
        deliverables=(StrategyDeliverable(kind="budget_allocation", source="Распредели бюджет."),)).resolve(text, None)
    context = PlanningContext()
    decision = ExecutionPolicy().decide(intent(IntentKind.MARKETING_STRATEGY), context)
    adapted, scoped = OrchestratorAdapter().adapt(decision, context, message=text, strategy_evidence=resolution)
    assert adapted.calendar_weeks == 5 and "0 ₽" in adapted.resource_limits[0]
    assert "budget_allocation" not in adapted.strategy_requirements
    assert any("Платное продвижение исключено" in line for line in scoped.constraints)


@pytest.mark.parametrize(("reserve", "accepted"), [
    ("2 000", True), ("2 000 RUB", True), ("2000 евро", False), ("12 000 ₽", False),
])
def test_included_reserve_respects_currency_and_total(reserve, accepted):
    source = f"Всего 10 000 ₽, включая резерв {reserve}."
    result = StrategyEvidence(budget=(*quote(source, "10 000 ₽"), *quote(source, reserve))).resolve(source, None)
    if accepted:
        assert not result.missing and result.resources.included_reserve == Decimal("2000")
    else:
        assert result.missing == ("budget",)


@pytest.mark.parametrize("source,quantity,period", [
    ("Платного бюджета нет в месяц", "Платного бюджета нет", "в месяц"),
    ("no paid budget per month", "no paid budget per month", "в месяц"),
    ("Бюджет 0", "0", ""),
    ("Бюджет: 0.", "Бюджет: 0", ""),
    ("Budget 0 per week", "0 per week", "в неделю"),
])
def test_currency_free_zero_budget_is_explicit_and_retains_cadence(source, quantity, period):
    result = StrategyEvidence(budget=quote(source, quantity)).resolve(source, None)
    assert result.missing == ()
    assert result.resources.budget == (Decimal(0), None)
    assert result.resources.budget_period == period
    suffix = f" ({period})" if period else ""
    assert result.report(None) == (f"Платный бюджет отсутствует{suffix}.",)
    assert result.schedule(None, ("budget_allocation",)).spending_limit is None


@pytest.mark.parametrize("source", ["Есть 0 окон.", "Бюджет 0 или 100.", "Бюджет 0,5.", "Бюджет 0–10."])
def test_unlabelled_or_ambiguous_zero_does_not_authorize_zero_budget(source):
    result = StrategyEvidence(budget=quote(source, "0")).resolve(source, None)
    assert result.missing == ("budget",)


def test_cropped_zero_quote_cannot_hide_a_fractional_budget():
    result = StrategyEvidence(budget=quote("Бюджет 0", "0")).resolve("Бюджет 0,5.", None)
    assert result.missing == ("budget",)


@pytest.mark.parametrize("quantity", ["5 заказов в неделю", "12 изделий за неделю", "9 units per week"])
@pytest.mark.parametrize("ambiguous", [True, False])
def test_order_capacity_is_not_a_visit_quota(quantity, ambiguous):
    message = f"Лимит выпуска {quantity}."
    evidence = StrategyEvidence(
        ambiguities=("weekly_visits",) if ambiguous else (),
        weekly_visits=() if ambiguous else quote(message, quantity),
    )
    result = evidence.resolve(message, None)
    assert not result.questions
    assert result.resources.weekly_visits is None
    assert quantity in " ".join(result.report(None))
    assert "выезд" not in " ".join(result.report(None))


@pytest.mark.parametrize("message", [
    "За прошлый месяц до 8 заказов в неделю.",
    "Гипотеза — 8 заказов в неделю.",
    "Цель — 8 заказов в неделю.",
    "Лимит 8 заказов в неделю. С выездами пока не ясно.",
    "Лимит от 4 до 8 заказов в неделю.",
    "Например, лимит 8 заказов в неделю.",
    "План партнёра, лимит 8 заказов в неделю.",
    "Цель, лимит 8 заказов в неделю.",
    "В прошлом месяце, лимит 8 заказов в неделю.",
    "Лимит 8 заказов в неделю. Лимит 2 заказа в неделю.",
])
def test_production_phrase_cannot_clear_real_uncertainty(message):
    result = StrategyEvidence(ambiguities=("weekly_visits",)).resolve(message, None)
    assert result.missing == ("weekly_visits",)
    if "выездами" in message:
        assert result.production_limit == "8 заказов в неделю"
    else:
        assert not result.report(None)


def test_separate_production_and_travel_limits_remain_unrelated():
    limits = "Бюджет 0 ₽, мощности хватает не более чем на 11 единиц в неделю."
    travel = "До 2 выездов в неделю."
    evidence = StrategyEvidence(weekly_visits=quote(travel, "2 выездов в неделю"))
    result = evidence.resolve(limits + " " + travel, None)
    assert result.resources.weekly_visits == 2
    assert result.production_limit == "11 единиц в неделю"
    assert not result.questions
    assert evidence.resolve(limits + " " + travel, limits).production_limit is None

    mixed = StrategyEvidence(weekly_visits=(
        *quote(limits, "11 единиц в неделю"), *quote(travel, "2 выездов в неделю"),
    )).resolve(limits + " " + travel, None)
    assert not mixed.missing and mixed.resources.weekly_visits == 2
    assert mixed.production_limit == result.production_limit


@pytest.mark.parametrize("quantity", ["9 комплектов в неделю", "17 коробок в неделю", "0 деталей в неделю"])
def test_weekly_work_and_output_are_both_preserved(quantity):
    message = f"Ресурс 4 часа в неделю и не более {quantity}."
    evidence = StrategyEvidence(weekly_hours=quote(message, "4 часа в неделю"))
    resolved = evidence.resolve(message, None)
    report = " ".join(resolved.report(None))
    assert "4 ч в неделю" in report and f"не более {quantity}" in report
    assert resolved.resources.weekly_visits is None


@pytest.mark.parametrize("text", [
    "Цель 4 часа в неделю и не более 5 деталей в неделю.",
    "Если ресурс 4 часа в неделю и не более 5 деталей в неделю.",
    "Ресурс 4 часа в неделю и не более 5 деталей в неделю при наличии сырья.",
    "Ресурс 4 часа в неделю и не более 5 выездов в неделю.",
    "Ресурс 4 часа в неделю и не более 2 часов в неделю.",
    "Ресурс 4 часа в неделю и не более 500 рублей в неделю.",
    "Ресурс 4 часа в неделю и не более 9 окон в неделю.",
])
def test_do_not_strip_qualified_or_unrelated_limits(text):
    assert not StrategyEvidence().resolve(text, None).report(None)


def test_all_resource_categories_fit_existing_graph_contract():
    evidence = StrategyEvidence(
        budget=quote("Бюджет 500 ₽.", "500 ₽"),
        weekly_hours=quote("Могу 3 часа в неделю.", "3 часа в неделю"),
        weekly_visits=quote("До 2 выездов в неделю.", "2 выездов в неделю"),
        booking_capacity=quote("Доступно 12 окон.", "12 окон"),
    )
    text = "Бюджет 500 ₽. Могу 3 часа в неделю. До 2 выездов в неделю. Доступно 12 окон. Лимит 8 заказов в неделю."
    lines = evidence.resolve(text, None).report(None)
    assert len(lines) <= 4 and all(len(line) <= 800 for line in lines)
    assert all(value in " ".join(lines) for value in ("500 ₽", "3 ч", "2 выездов", "12", "8 заказов"))

def test_combined_ceiling_normalizes_spacing_and_does_not_override_conflicting_hours():
    line = "Ресурс 4 часа в неделю и не более 10" + " " * 900 + "коробок в неделю."
    resolved = StrategyEvidence().resolve(line, None)
    assert resolved.resources.weekly_hours == 4
    assert resolved.production_limit == "10 коробок в неделю"
    assert not StrategyEvidence().resolve(line, line).report(line)
    other = "Доступно 2 часа в неделю."
    evidence = StrategyEvidence(weekly_hours=quote(other, "2 часа в неделю"))
    assert evidence.resolve(line + " " + other, None).missing == ("weekly_hours",)


@pytest.mark.parametrize("quantity", ["6 заказов в неделю", "12 изделий за неделю", "9 units per week"])
@pytest.mark.parametrize("proposal", ["empty", "wrong_unit", "both"])
def test_production_does_not_invent_an_appointment_requirement(quantity, proposal):
    message = f"Потолок бюджета 0 ₽, время 2 часа в неделю, мощности хватает не более чем на {quantity}."
    evidence = StrategyEvidence(
        ambiguities=("booking_capacity",) if proposal != "wrong_unit" else (),
        booking_capacity=quote(message, quantity) if proposal != "empty" else (),
    )
    result = evidence.resolve(message, None)
    assert not result.questions
    assert result.production_limit == quantity
    assert result.resources.booking_capacity is None and result.resources.weekly_slots is None


@pytest.mark.parametrize("uncertainty", ["Места в группе не подтверждены.", "Запись по согласованию.",
                                          "Количество окон неизвестно.", "Slots to be confirmed.",
                                          "Оставим место для записи.", "Бронирование по телефону."])
def test_real_appointment_uncertainty_survives_an_order_limit(uncertainty):
    result = StrategyEvidence(ambiguities=("booking_capacity",)).resolve(
        "Лимит выпуска 4 заказа в неделю. " + uncertainty, None)
    assert result.missing == ("booking_capacity",)


@pytest.mark.parametrize("subject", ["Местный магазин.", "Аудитория — местные жители.", "Нужно записать видео."])
def test_unrelated_local_and_media_terms_are_not_appointment_evidence(subject):
    result = StrategyEvidence(ambiguities=("booking_capacity",)).resolve(
        subject + " Лимит выпуска 4 заказа в неделю.", None)
    assert not result.questions
    assert result.production_limit == "4 заказа в неделю"


def test_seats_do_not_multiply_historical_cost_per_appointment():
    source = "Есть 6 мест в группе. Бюджет 24000 ₽."
    result = StrategyEvidence(
        booking_capacity=quote(source, "6 мест"), budget=quote(source, "24000 ₽"),
    ).resolve(source, HISTORY)
    assert not result.missing and result.resources.booking_capacity is None
    report = " ".join(result.report(HISTORY))
    assert "Места — 6" in report and "окон" not in report and "3600 ₽" not in report
    assert result.schedule(HISTORY, ("budget_allocation",)).spending_limit == "12000"


def test_concurrent_seat_slot_and_output_limits_stay_distinct():
    source = "Доступно 6 мест в неделю и 4 окна в неделю. Лимит 8 заказов в неделю."
    result = StrategyEvidence(booking_capacity=(
        *quote(source, "6 мест в неделю"), *quote(source, "4 окна в неделю"), *quote(source, "8 заказов в неделю"),
    )).resolve(source, None)
    assert not result.questions
    lines = result.report(None)
    assert len(lines) <= 4
    report = " ".join(lines)
    assert all(v in report for v in ("Места — 6 в неделю", "Свободные окна — 4 в неделю", "8 заказов в неделю"))


@pytest.mark.parametrize("unit", ["сотрудников", "недель", "работников", "специалистов", "мест"])
def test_staff_and_calendar_are_not_weekly_output(unit):
    result = StrategyEvidence().resolve(f"Ресурс 2 часа в неделю и не более 6 {unit} в неделю.", None)
    assert result.production_limit is None
