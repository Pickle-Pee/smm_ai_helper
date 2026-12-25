"""Current structured fields must survive into the server-rendered resource section."""
from app.marketing_copilot import ContextResolver, ExecutionPolicy, OrchestratorAdapter
from app.marketing_copilot.contracts import IntentKind
from app.marketing_copilot.http_context import entry
from app.marketing_orchestrator import MarketingOrchestratorPlanner
from app.marketing_orchestrator.strategy import strategy_resource_report
from app.module_registry import ModuleId
from tests.test_marketing_copilot import intent


def test_strategy_brief_preserves_confirmed_scope_without_relabeling_targets_as_capacity():
    fields = dict(product="Рисование", product_truth="Уроки в студии", target="Взрослые",
                  business_goal="Заполнить 8 мест.", geography="Омск, радиус 4 км.",
                  economics="За прошлый год 50 продаж. Запас ограничен 75 наборами. Не выезжаем.")
    context = ContextResolver().resolve(
        current_request=tuple(entry(k, v) for k, v in fields.items()),
        brand_profile=(entry("geography", "Тула", layer="brand"),),
    )
    message = ("План на месяц.\nГеография: Омск, радиус 4 км.\nЦель: Заполнить 8 мест."
               "\nОграничения: Запас ограничен 75 наборами. Не выезжаем.")
    proposal = intent(IntentKind.MARKETING_STRATEGY, requested_output="План")
    decision = ExecutionPolicy().decide(proposal, context)
    adapter = OrchestratorAdapter()
    meaning, scoped = adapter.adapt(decision, context, message=message)
    plan = MarketingOrchestratorPlanner().plan(meaning, scoped)
    node = next(n for n in plan.nodes if n.module_id is ModuleId.VIRTUAL_CMO)
    packet = node.context_packet
    from app.module_execution.executors.virtual_cmo import VirtualCMOExecutor
    data = VirtualCMOExecutor(model_call=None).model_input_for(node, {"context": {"known_facts": []}}, (), {})
    assert data["operating_limits"] == strategy_resource_report(packet)
    assert "service radius" in " ".join(data["required_strategic_deliverables"])
    rendered = " ".join(strategy_resource_report(packet))
    assert "Омск, радиус 4 км." in rendered and "Тула" not in rendered
    assert "Цель: Заполнить 8 мест." in rendered and "окон" not in rendered
    assert "Запас ограничен 75 наборами. Не выезжаем." in rendered and "50 продаж" not in rendered
    for conflict in ("География: Тула", "Ограничения: Запас ограничен 75 наборами. Выезжаем.",
                     "Цель: Заполнить 8 мест.\nЦель: Заполнить 3 места."):
        proposal, _ = adapter.adapt(decision, context, message=conflict)
        assert not proposal.resource_limits


def test_full_report_keeps_computed_limits_and_only_whole_fields_that_fit():
    from app.marketing_copilot.orchestrator_adapter import _brief_limits

    limits = ("a", "b", "c", "x" * 740)
    goal = "Весь бриф " * 20
    context = ContextResolver().resolve(current_request=(
        entry("geography", "Тула"), entry("business_goal", goal.strip()),
    ))
    lines = _brief_limits(context, f"География: Тула\nЦель: {goal}", limits)
    assert lines[:3] == limits[:3] and lines[3].startswith(limits[3])
    assert len(lines[3]) <= 800 and "Тула" in lines[3] and "Весь бриф" not in lines[3]


def test_budget_period_preserved_only_from_matching_current_economics():
    from app.marketing_copilot.orchestrator_adapter import _brief_limits

    budget = "35 000 ₽ на 6 недель."
    history = "В прошлом месяце потратили 25 000 ₽."
    context = ContextResolver().resolve(current_request=(entry("economics", f"{budget} {history}"),))
    for value in (history, "35 000 ₽", "35 000 ₽ на 3 недели.", f"{budget}\nБюджет: {history}"):
        assert not _brief_limits(context, f"Бюджет: {value}", ())
    report = _brief_limits(context, f"Бюджет: {budget}\nИсходные метрики: {history}", ())
    assert len(report) == 1 and budget in report[0] and history not in report[0]


def test_currency_abbreviation_is_not_an_end_of_budget():
    from app.marketing_copilot.orchestrator_adapter import _brief_limits

    for value, rest in (("35 000 руб.", "на 6 недель."), ("35 тыс.", "рублей на месяц.")):
        context = ContextResolver().resolve(current_request=(entry("economics", f"{value} {rest}"),))
        assert not _brief_limits(context, f"Бюджет: {value}", ())
