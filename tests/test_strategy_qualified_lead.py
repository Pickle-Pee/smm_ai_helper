"""Explicit qualified-lead criteria are independently observable in saved strategy results."""
import asyncio
from dataclasses import replace
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.marketing_copilot.api_contracts import RunResponse, RunStatus
from app.marketing_copilot.contracts import IntentKind
from app.marketing_copilot.execution_policy import ExecutionPolicy
from app.marketing_copilot.orchestrator_adapter import OrchestratorAdapter
from app.marketing_copilot.presentation import coverage_presentation, module_presentation
from app.marketing_orchestrator import MarketingOrchestratorPlanner
from app.marketing_orchestrator.strategy import (
    LEAD_DEFINITION, LEAD_DEFINITION_MISSING, SCENARIO, WEEKLY_MEASUREMENT_MISSING,
    explicitly_requests_lead_definition, requested_lead_definition,
)
from app.models import JobStatus
from app.module_execution import ModuleExecutionRequest
from app.module_execution.acceptance import fully_accepted
from app.module_execution.executors.common import ExecutorOutputError
from app.module_execution.executors.provider_language import RU_CMO_PATTERN
from app.module_registry import ModuleRegistry
from app.orchestration_runtime import PlanCompiler
from app.orchestration_runtime.serialization import plan_from_json, plan_to_json
from app.orchestration_runtime.service import GraphExecutionService, evaluate_result
from bot.copilot_contracts import RunResponse as BotRunResponse
from bot.copilot_rendering import run as render_run
from tests.test_marketing_copilot import intent
from tests.test_module_executors import fact
from tests.test_strategy_builder import StrategyModel, strategy_compiled, strategy_context, strategy_executors
from tests.test_strategy_deliverables_postgresql import WEEKS


QA_BIZ_10 = (
    "Предложи позиционирование и понедельный органический план на 8 недель при 3 часах в неделю. "
    "Напиши короткий образовательный пост и определи квалифицированную заявку."
)
SUMMARY = "Оценивайте пригодность входящих обращений перед продолжением продвижения."
TRIGGER = "Пересмотреть канал, если он приносит обращения вне объёма услуги."
DEFINITION = (
    "Предлагаемое определение. Кто — основатель или руководитель маркетинга малого бизнеса. "
    "Задача — оценка посадочной страницы или рекламных кампаний. "
    "Подтверждение — готов описать проблему и обсудить аудит."
)


@pytest.mark.parametrize(("message", "required"), [
    (QA_BIZ_10, True),
    ("Create an organic plan and define what counts as a qualified lead.", True),
    ("Составь стратегию. Сформулируй критерии квалификации заявок.", True),
    ("Составь стратегию и определи, что считать квалифицированной заявкой.", True),
    ("План на 8 недель с целью получить квалифицированные заявки.", False),
    ("Составь стратегию и не определяй квалифицированную заявку.", False),
])
def test_definition_requires_an_explicit_deliverable(message, required):
    assert explicitly_requests_lead_definition(message) is required


def test_definition_can_be_generated_under_the_russian_provider_pattern():
    assert re.fullmatch(RU_CMO_PATTERN, f"{SUMMARY} {DEFINITION}")


@pytest.mark.parametrize(("measurements", "expected"), [
    (("число записей", "доля записавшихся, пришедших на визит"), RunStatus.COMPLETED),
    (("число записей", None), RunStatus.COMPLETED_WITH_LIMITATIONS),
    (("число записей", "нужно уточнить"), RunStatus.COMPLETED_WITH_LIMITATIONS),
])
def test_requested_weekly_measurements_control_strategy_coverage(measurements, expected):
    async def exercise():
        message = "Составь план на 2 недели и объясни, что измерять каждую неделю."
        context = strategy_context()
        intent_result = intent(IntentKind.MARKETING_STRATEGY, requested_output=message, calendar_horizon="2 недели")
        decision = ExecutionPolicy().decide(intent_result, context, message=message)
        meaning, scoped = OrchestratorAdapter().adapt(decision, context, message=message)
        source = MarketingOrchestratorPlanner(experiments_enabled=False).plan(meaning, scoped)
        model = StrategyModel()
        executors = strategy_executors(model)
        plan = PlanCompiler(ModuleRegistry.load("1.3.0"), executors).compile(source)
        node = next(part for part in plan.nodes if part.module_id == "VIRTUAL_CMO")
        items = [f"{action.rstrip('.')}. Измерение — {check}." if check else action
                 for action, check in zip(WEEKS, measurements)]

        def output(raw, data):
            assert "Every week must contain" in data["calendar_requirement"]
            for statement in raw["outputs"]:
                if statement["output_name"] == "roadmap":
                    statement["items"] = items

        model.change = output
        request = ModuleExecutionRequest(execution_id="weekly-measurements", module_id=node.module_id,
            objective=node.objective, expected_outputs=node.expected_outputs, context_packet=node.context_packet)
        accepted = await executors.resolve(node.binding.executor_key).execute(request)
        graph = GraphExecutionService(executors=executors)
        graph._plan = AsyncMock(return_value=(1, plan))
        jobs = {step.node_id: SimpleNamespace(status=JobStatus.SUCCEEDED) for step in plan.nodes}
        artifacts = {step.node_id: accepted if step is node else None for step in plan.nodes}
        graph._graph_state = AsyncMock(return_value=(jobs, artifacts))
        graph._queue_run_notice = AsyncMock()
        saved = SimpleNamespace(run_id="weekly-measurements", status="running")
        assert await graph._advance_locked(None, saved) == []
        assert RunStatus(saved.status.upper()) is expected
        missing = expected is RunStatus.COMPLETED_WITH_LIMITATIONS
        assert any(item["code"] == WEEKLY_MEASUREMENT_MISSING for item in saved.state_json["limitations"]) is missing
        visible = module_presentation(accepted, calendar_weeks=2)
        assert visible.roadmap.items == [f"Неделя {week}. {item}" for week, item in enumerate(items, 1)]

    asyncio.run(exercise())


def test_pre_change_compiled_plan_remains_compatible():
    plan = strategy_compiled()
    # Compiled by the pre-change worktree using the same fixture.
    assert plan.source_plan_id == "60901812031c51514858a2d5e1b16516b0a477f7395bdf12d916b5fb815329f4"
    assert plan.execution_fingerprint == "40c1c0ff57be50d8053e95310081460420410dcc08c14a74c55ea9d8ecb2dfe6"
    assert plan_from_json(plan_to_json(plan)) == plan
    assert all(not requested_lead_definition(node.context_packet) for node in plan.nodes)


def test_supplied_context_cannot_add_the_internal_requirement():
    context = strategy_context()
    forged = fact(LEAD_DEFINITION, True, scenario_relevance=frozenset({SCENARIO}))
    assert strategy_compiled(replace(context, known_facts=(*context.known_facts, forged))) == strategy_compiled(context)


@pytest.mark.parametrize(("definition", "status"), [
    (DEFINITION, RunStatus.COMPLETED),
    ("Определить критерии квалификации после первых обращений.", RunStatus.COMPLETED_WITH_LIMITATIONS),
    (DEFINITION.replace("готов описать проблему и обсудить аудит.", "не определено."), RunStatus.COMPLETED_WITH_LIMITATIONS),
    (None, RunStatus.COMPLETED_WITH_LIMITATIONS),
    (DEFINITION.replace("готов описать проблему", "указал 3 проблемы"), RunStatus.FAILED),
])
def test_qualification_has_distinct_coverage_and_preserves_existing_decision_triggers(definition, status):
    async def exercise():
        model = StrategyModel()
        executors = strategy_executors(model)
        context = strategy_context()
        parsed = intent(IntentKind.MARKETING_STRATEGY, requested_output=QA_BIZ_10,
                        ready_post_requested=True, calendar_horizon="8 недель")
        decision = ExecutionPolicy().decide(parsed, context, message=QA_BIZ_10)
        meaning, scoped = OrchestratorAdapter().adapt(decision, context, message=QA_BIZ_10)
        source = MarketingOrchestratorPlanner(experiments_enabled=False).plan(meaning, scoped)
        compiled = PlanCompiler(ModuleRegistry.load("1.3.0"), executors).compile(source)
        plan = plan_from_json(plan_to_json(compiled))
        assert plan == compiled
        assert [node.node_id for node in plan.nodes if requested_lead_definition(node.context_packet)] == ["virtual_cmo"]
        assert [node.node_id for node in plan.nodes] == ["positioning", "virtual_cmo", "creator"]
        node = next(node for node in plan.nodes if node.node_id == "virtual_cmo")

        def output(raw, data):
            assert data["lead_definition_frames"]
            assert all(f["label"] != LEAD_DEFINITION for f in data["context"]["known_facts"])
            assert all(f["input_key"] != LEAD_DEFINITION for f in data["local_evidence"])
            assert data["requested_calendar_weeks"] == 8
            for statement in raw["outputs"]:
                if statement["output_name"] == "roadmap":
                    statement["items"] = WEEKS
                if statement["output_name"] == "decision_triggers.":
                    statement["text"] = f"{SUMMARY} {definition}" if definition else SUMMARY
                    statement["items"] = [TRIGGER]

        model.change = output
        request = ModuleExecutionRequest(execution_id="qualified-lead", module_id=node.module_id,
            objective=node.objective, expected_outputs=node.expected_outputs, context_packet=node.context_packet)
        cmo = executors.resolve(node.binding.executor_key)
        if status is RunStatus.FAILED:
            with pytest.raises(ExecutorOutputError):
                await cmo.execute(request)
            return
        accepted = await cmo.execute(request)
        quality = evaluate_result(request.execution_id, accepted, request.upstream_results)
        assert fully_accepted(accepted, quality["accepted_result_ids"], quality["accepted_claim_ids"])

        graph = GraphExecutionService(executors=executors)
        graph._plan = AsyncMock(return_value=(1, plan))
        jobs = {step.node_id: SimpleNamespace(status=JobStatus.SUCCEEDED) for step in plan.nodes}
        # Positioning and Creator artifacts are outside this transition test.
        artifacts = {**{step.node_id: None for step in plan.nodes}, "virtual_cmo": accepted}
        graph._graph_state = AsyncMock(return_value=(jobs, artifacts))
        graph._queue_run_notice = AsyncMock()
        saved = SimpleNamespace(run_id="qualification", status="running")
        assert await graph._advance_locked(None, saved) == []
        assert RunStatus(saved.status.upper()) is status
        graph._queue_run_notice.assert_awaited_once()

        coverage = coverage_presentation(saved.state_json, {step.node_id: step.module_id for step in plan.nodes})
        missing = status is RunStatus.COMPLETED_WITH_LIMITATIONS
        assert any(item["code"] == LEAD_DEFINITION_MISSING for item in saved.state_json["limitations"]) is missing
        strategy = module_presentation(accepted, calendar_weeks=8)
        assert strategy.roadmap.items == [f"Неделя {week}. {action}" for week, action in enumerate(WEEKS, 1)]
        assert strategy.decision_triggers.text.startswith(SUMMARY)
        assert strategy.decision_triggers.items == [TRIGGER]
        public = RunResponse(run_id=saved.run_id, status=status, strategy=strategy, evidence_coverage=coverage)
        rendered = " ".join(render_run(BotRunResponse.model_validate_json(public.model_dump_json())))
        assert ("В результате нет запрошенного определения квалифицированной заявки." in rendered) is missing
        assert (DEFINITION in rendered) is (not missing)
        assert TRIGGER in rendered

    asyncio.run(exercise())
