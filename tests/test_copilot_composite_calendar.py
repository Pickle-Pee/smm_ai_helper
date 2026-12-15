"""A requested positioning plus a publication plan needs the strategy graph."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.marketing_copilot.application_contracts import CopilotRequest, ResultKind
from app.marketing_copilot.context_resolver import ContextEntry
from app.marketing_copilot.contracts import IntentKind
from app.marketing_copilot.factory import build_marketing_copilot_service
from app.marketing_orchestrator.strategy import (
    requested_calendar_weeks, requested_post_variant_count, requested_visual_brief,
)
from app.orchestration_runtime.contracts import NodeFailureMode
from app.orchestration_runtime.serialization import plan_from_json, plan_to_json
from tests.test_copilot_application import intent_model, run, service
from tests.test_strategy_builder import strategy_context, strategy_executors


@pytest.mark.parametrize("kind", [IntentKind.POSITIONING, IntentKind.MARKETING_STRATEGY, IntentKind.POST_GENERATION])
@pytest.mark.parametrize("request_text, weeks", [
    ("Сделай позиционирование и контент-план на 2 недели.", 2),
    ("Пожалуйста, подготовьте позиционирование и контент-план на 2 недели.", 2),
    ("Please create positioning and a content calendar for five weeks.", 5),
    ("Напиши позиционирование мастерской и контент-план на 2 недели.", 2),
    ("Create positioning for the studio and a content calendar for five weeks.", 5),
    ("Составь календарь публикаций на три недели и позиционирование бренда.", 3),
    ("Сформулируй позиционирование. Подготовь контент-план на четыре недели.", 4),
])
def test_composite_calendar_compiles_required_positioning_and_requested_materials(kind, request_text, weeks):
    message = request_text + " Дай три поста для новых клиентов и один бриф на баннер 4:5. Только таблица."
    executors = strategy_executors()
    graph = SimpleNamespace(executors=executors, start_compiled_run=AsyncMock())
    svc = build_marketing_copilot_service(
        intent_model=intent_model(kind, requested_output="Позиционирование"),
        executor_registry=executors, graph_service=graph, registry_version="1.3.0", experiments_enabled=False)
    context = strategy_context()
    result = asyncio.run(svc.execute(CopilotRequest(
        actor_id=1, request_id="bundle", message=message,
        current_request=tuple(ContextEntry(f.label, f) for f in context.known_facts))))
    assert result.kind is ResultKind.WORKFLOW_STARTED
    assert result.decision.intent.kind is IntentKind.MARKETING_STRATEGY
    graph.start_compiled_run.assert_awaited_once()
    plan = graph.start_compiled_run.await_args.kwargs["plan"]
    assert plan_from_json(plan_to_json(plan)) == plan
    positioning, cmo, creator = plan.nodes
    assert positioning.node_id == "positioning" and positioning.failure_mode is NodeFailureMode.REQUIRED
    assert cmo.dependency_node_ids == ("positioning",)
    assert requested_calendar_weeks(cmo.context_packet) == weeks
    assert creator.dependency_node_ids == ("virtual_cmo",)
    assert requested_post_variant_count(creator.context_packet) == 3
    brief, includes_posts = requested_visual_brief(creator.context_packet)
    assert "4:5" in brief and includes_posts


@pytest.mark.parametrize("message", [
    "Составь календарь публикаций, позиционирование уже утверждено.",
    "Составь календарь публикаций на три дня. Учти позиционирование бренда.",
    "Подготовь контент-план на две недели без позиционирования.",
    "Предложи контент-план на неделю. Позиционирование уже утверждено.",
])
def test_positioning_as_background_does_not_promote_a_calendar(message):
    assert run(service(IntentKind.MARKETING_STRATEGY), message).kind is ResultKind.CONVERSATION


def test_standalone_positioning_and_missing_strategy_inputs_keep_their_own_gates():
    single = run(service(IntentKind.POSITIONING), "Сформулируй позиционирование бренда.")
    assert "customer_job_or_need" in single.clarification.alternatives[0]
    bundle = run(service(IntentKind.POSITIONING), "Предложи позиционирование и календарь публикаций на 5 недель.")
    assert bundle.decision.scenario_key == "strategy_builder_v1"
    assert bundle.kind is ResultKind.NEEDS_INPUT
    assert "product_truth" in bundle.clarification.alternatives[0]


def test_recovered_explicit_calendar_cannot_bypass_horizon_limit():
    result = run(service(IntentKind.POSITIONING), "Составь позиционирование и контент-план на 15 недель.")
    assert result.kind is ResultKind.NEEDS_INPUT
    assert result.clarification.code == "invalid_calendar_horizon"


def test_a_separate_baseline_duration_does_not_hide_an_invalid_calendar():
    svc = build_marketing_copilot_service(
        intent_model=intent_model(IntentKind.POSITIONING, requested_output="Позиционирование по данным за 4 недели"),
        module_model=None)
    result = run(svc, "Составь позиционирование и контент-план на 15 недель.")
    assert result.clarification.code == "invalid_calendar_horizon"
