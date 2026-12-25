"""One internal application entry point. Providers and persistence are injected."""
import hashlib
import json
from dataclasses import replace
from socket import gaierror

import httpx
from pydantic import ValidationError

from app.marketing_orchestrator import AuthorizedContextFact, PlanningInputKey, PlanningStatus
from app.marketing_orchestrator.errors import InvalidInterpretationError
from app.marketing_orchestrator.quality_gates.contracts import BlockingReason, EvaluationBatch
from app.marketing_orchestrator.quality_gates.errors import QualityGateContractError
from app.marketing_orchestrator.strategy import (
    SCENARIO as STRATEGY_SCENARIO, explicitly_requests_external_basis,
    explicitly_requests_market_research, explicitly_requests_researched_strategy, external_research_nodes,
)
from app.marketing_tools import ToolInputNeeded
from app.marketing_tools.financial_metrics import QUESTIONS
from app.marketing_tools.observed_metrics import ObservationsNeeded
from app.module_execution import ModuleExecutionRequest
from app.module_execution.acceptance import fully_accepted
from app.module_registry import ModuleId, ModuleResultStatus
from app.orchestration_runtime.errors import CompilationError
from app.services.safe_http import UnsafeURL
from .application_contracts import (
    Clarification, CopilotExecutionResult, CopilotRequest, ResultKind, WorkflowStarted,
)
from .market_request import market_entries, market_request
from app.marketing_tools.calendar_plan import resolve_calendar, UnclearCalendar
from .context_resolver import ContextEntry
from .context_projection import InterpretedRequest, merge_projected_context, validate_interpreted_request
from .contracts import CopilotContractError, ExecutionMode, IntentKind, ReasonCode
from .observability import stage_timing
from .orchestrator_adapter import UnclearOutput


def identity(*parts):
    return hashlib.sha256(json.dumps(parts, ensure_ascii=True, separators=(",", ":")).encode()).hexdigest()


def source_entries(entries):
    """Canonicalize the executor's legacy URL slot before resolving precedence."""
    canonical = PlanningInputKey.COMPETITOR_OR_CATEGORY_SCOPE
    return tuple(ContextEntry(canonical.value, replace(entry.fact, label=canonical.value, input_key=canonical))
                 if entry.fact.label in {"competitor_url", canonical.value} and entry.fact.input_key is None else entry
                 for entry in entries)


class MarketingCopilotService:
    def __init__(self, *, interpreter, resolver, policy, adapter, planner, compiler,
                 metadata, dispatcher, evaluator, graph_service, tools):
        self.interpreter, self.resolver, self.policy = interpreter, resolver, policy
        self.adapter, self.planner, self.compiler = adapter, planner, compiler
        self.metadata, self.dispatcher, self.evaluator = metadata, dispatcher, evaluator
        self.graph_service, self.tools = graph_service, tools

    async def execute(self, request: CopilotRequest, *, interpreted: InterpretedRequest | None = None,
                      telegram_brand=None, workspace_scope=None) -> CopilotExecutionResult:
        if type(request) is not CopilotRequest:
            raise CopilotContractError("Expected CopilotRequest")
        request.__post_init__()
        if interpreted is None:
            with stage_timing("intent_interpretation", request_key=request.request_id, user_id=request.actor_id):
                interpreted = await self.interpreter.interpret_request(request.message)
        interpreted = validate_interpreted_request(interpreted, request.message)
        intent = interpreted.intent
        if (
            intent.kind in {IntentKind.MARKETING_STRATEGY, IntentKind.MARKET_ANALYSIS, IntentKind.COMPETITOR_ANALYSIS,
                            IntentKind.COMPARATIVE_POSITIONING}
            and explicitly_requests_researched_strategy(request.message)
        ):
            intent = intent.model_copy(update={
                "kind": IntentKind.MARKETING_STRATEGY, "ambiguous": False, "external_evidence_required": True,
            })
        entries = list(merge_projected_context(
            source_entries(request.current_request), interpreted.projection, request.message,
            request_scoped=frozenset(entry.semantic_key for entry in request.owned_site_context)))
        if (intent.kind is IntentKind.COMPETITOR_ANALYSIS and market_request(request.message)
                and not any(e.semantic_key in {"competitor_urls", "competitor_or_category_scope"} and e.fact.value
                            for e in entries)):
            intent = intent.model_copy(update={"kind": IntentKind.MARKET_ANALYSIS})
        if intent.kind is IntentKind.MARKET_ANALYSIS:
            market_entries(request.message, entries)
        # Only literal request references, verified by the interpreter, enter as targets.
        # Existing explicit entries (including empty masks) retain precedence.
        # An owned-source declaration requires explicitly scoped competitor context;
        # raw message URLs cannot assign roles in this mixed-source request.
        keys = {entry.semantic_key for entry in entries}
        # Presence, including empty masks, declares caller-scoped source roles.
        # Other literal URLs may be market sources or explicitly ignored.
        scoped_source_roles = keys & {
            "competitor_urls", PlanningInputKey.COMPETITOR_OR_CATEGORY_SCOPE.value,
            "market_source_urls", "market_sources",
        }
        legacy_competitor_urls = not scoped_source_roles and request.owned_site_url is None and intent.kind in {
            IntentKind.COMPETITOR_ANALYSIS, IntentKind.COMPARATIVE_POSITIONING,
        }
        if legacy_competitor_urls and len(intent.provided_urls) == 1:
            key = PlanningInputKey.COMPETITOR_OR_CATEGORY_SCOPE
            if key.value not in keys:
                entries.append(ContextEntry(key.value, AuthorizedContextFact(
                    fact_id="request.competitor.source", label=key.value, value=intent.provided_urls[0],
                    input_key=key, source="literal current request URL; unverified fetch target",
                    module_relevance=frozenset({ModuleId.COMPETITOR_ANALYSIS}),
                )))
        context = self.resolver.resolve(
            current_request=tuple(entries), project_run=source_entries(request.project_run),
            owned_site_context=request.owned_site_context,
            brand_profile=source_entries(request.brand_profile), conversation=source_entries(request.conversation),
            authorized_upstream_findings=request.authorized_upstream_findings,
            available_tools=request.available_tools, assumptions=request.assumptions, constraints=request.constraints,
        )
        decision = self.policy.decide(intent, context, message=request.message, has_prior_chat=request.has_prior_chat)

        def result(kind, **payload):
            return CopilotExecutionResult(request_id=request.request_id,
                execution_id=identity("copilot.request.v1", request.actor_id, request.request_id),
                decision=decision, kind=kind, **payload)

        def needs(code, alternatives=(("request_context",),), reasons=()):
            return result(ResultKind.NEEDS_INPUT, clarification=Clarification(code, alternatives, reasons))

        single_target = intent.kind in {IntentKind.COMPETITOR_ANALYSIS, IntentKind.COMPARATIVE_POSITIONING}
        multiple_explicit = any(
            fact.label == "competitor_urls" and isinstance(fact.value, tuple) and len(fact.value) > 1
            for fact in context.project_context
        )
        if (legacy_competitor_urls and len(intent.provided_urls) > 1) or (single_target and multiple_explicit):
            return needs("single_competitor_required", (("one_competitor_url",),))

        if decision.mode is ExecutionMode.CONVERSATION:
            if ReasonCode.CONVERSATION_REQUEST in decision.reason_codes:
                return result(ResultKind.CONVERSATION, conversation_delegate=True)
            if ReasonCode.POSITIONING_CONTEXT_MISSING in decision.reason_codes:
                return needs(ReasonCode.POSITIONING_CONTEXT_MISSING.value,
                             (self.policy.missing_positioning_inputs(context),))
            return needs(decision.reason_codes[0].value)
        if decision.mode is ExecutionMode.DIRECT_TOOL:
            tool = self.tools.resolve(decision.tool_key)
            try:
                if request.calculation is not None:
                    output = tool.execute(request.calculation)
                elif request.previous_calculation_input:
                    output = tool.calculate_message(request.message, previous=request.previous_calculation_input)
                else:
                    output = tool.calculate_message(request.message)
            except ObservationsNeeded as exc:
                return needs("observed_metrics_incomplete", ((exc.field,),))
            except ToolInputNeeded as exc:
                return needs(exc.code, exc.alternatives)
            except ValidationError:
                return needs("invalid_calculation_range", (("valid_numeric_parameters",),))
            return result(ResultKind.DIRECT_RESULT, direct_result=output)

        if decision.module_id is ModuleId.COPY_EDITOR:
            return needs("original_text_required", (("original_text",),))
        missing_market_source = False
        if decision.module_id is ModuleId.MARKET_ANALYSIS:
            known = {fact.input_key.value if fact.input_key else fact.label
                     for fact in (*context.known_facts, *context.project_context)}
            if not known.intersection({"product", "product_or_category"}):
                return needs("market_category_required", (("product_or_category",),))
            missing_market_source = not known.intersection(
                {"market_source_urls", "market_sources", "inline_market_excerpts"})
            if intent.external_evidence_required and missing_market_source:
                return needs("external_evidence_required", (("market_research_source",),))

        strategy_evidence = None
        if decision.scenario_key == STRATEGY_SCENARIO:
            try:
                calendar = resolve_calendar(request.message)
            except UnclearCalendar as exc:
                return needs("strategy_resources_unclear", (("strategy_calendar_weeks",),), (str(exc),))
            if calendar and calendar.weeks is not None and not 1 <= calendar.weeks <= 12:
                return needs("invalid_calendar_horizon", (("calendar_horizon_1_to_12_weeks",),))
            if interpreted.strategy is not None:
                strategy_evidence = interpreted.strategy.resolve(request.message, intent.actual_funnel)
                if strategy_evidence.missing:
                    fields = tuple(f"strategy_{field}" for field in strategy_evidence.missing)
                    return needs("strategy_resources_unclear", (fields,), strategy_evidence.questions)
        try:
            interpretation, scoped = self.adapter.adapt(decision, context, message=request.message,
                                                        strategy_evidence=strategy_evidence)
        except UnclearOutput as exc:
            return needs("output_shape_unclear", (("requested_output",),), (str(exc),))
        except ObservationsNeeded as exc:
            return needs("strategy_resources_unclear", ((exc.field,),), (QUESTIONS[exc.field],))
        try:
            plan = self.planner.plan(interpretation, scoped)
        except InvalidInterpretationError:
            if interpretation.scenario_key != "strategy_builder_v1":
                raise
            return needs("invalid_strategy_research", (("up_to_three_valid_competitor_urls",),))
        if plan.planning_status is not PlanningStatus.VALIDATED:
            questions = tuple(q.input_key.value for q in plan.blocking_questions)
            return needs("planning_" + plan.planning_status.value.lower(), (questions or ("supported_request",),))
        if decision.mode is ExecutionMode.WORKFLOW:
            required_research = frozenset()
            if decision.scenario_key == STRATEGY_SCENARIO:
                market_required = explicitly_requests_market_research(request.message)
                external_required = intent.external_evidence_required and explicitly_requests_external_basis(request.message)
                if market_required or external_required:
                    required_research = external_research_nodes(plan.nodes, market_only=market_required)
                    if not required_research:
                        field = "market_research_source" if market_required else "external_research_source"
                        return needs(ReasonCode.EXTERNAL_EVIDENCE_REQUIRED.value, ((field,),))
            try:
                compiled = (self.compiler.compile(plan, required_research=required_research)
                            if required_research else self.compiler.compile(plan))
            except CompilationError:
                return needs("unsupported_execution_plan")
            if self.graph_service is None:
                return needs("workflow_capability_unavailable")
            # Identity deliberately excludes plan: the graph service compares persisted
            # compiled identity and raises conflict for another plan under this key.
            run_id = identity("copilot.run.v1", request.actor_id, request.request_id)
            options = {"telegram_brand": telegram_brand} if telegram_brand else {}
            if workspace_scope is not None:
                options["workspace_scope"] = workspace_scope
            await self.graph_service.start_compiled_run(owner_id=request.actor_id, run_id=run_id, plan=compiled, **options)
            return result(ResultKind.WORKFLOW_STARTED, workflow=WorkflowStarted(run_id, compiled.source_plan_id))

        node = plan.nodes[0]
        binding = self.metadata.get(node.module_id).execution_binding
        if binding is None:
            return needs("module_not_execution_bound")
        execution_id = identity("copilot.module.v1", request.actor_id, request.request_id, plan.plan_id)
        invocation = ModuleExecutionRequest(
            execution_id=execution_id, module_id=node.module_id, objective=node.objective,
            expected_outputs=node.expected_outputs, context_packet=node.context_packet,
        )
        try:
            output = await self.dispatcher.dispatch(binding, invocation)
        except (httpx.HTTPError, TimeoutError, UnsafeURL, gaierror):
            return needs("provider_unavailable", (("accessible_source_or_retry",),))
        normalized = output.normalized_result
        try:
            evaluation = self.evaluator.evaluate(EvaluationBatch(batch_id="bat_" + execution_id[:48], results=(normalized,)))
        except QualityGateContractError:
            return needs("quality_contract_rejected")
        if normalized.module_status is ModuleResultStatus.BLOCKED:
            reasons = tuple(sorted(r.value for r in normalized.blocking_reasons))
            # A declared URL is not usable evidence when every page is empty or unavailable.
            if missing_market_source or (
                node.module_id is ModuleId.MARKET_ANALYSIS
                and BlockingReason.MISSING_BLOCKING_INPUT in normalized.blocking_reasons
            ):
                return needs("module_blocked", (("market_research_source",),), reasons)
            return needs("module_blocked", reasons=reasons)
        manifest = evaluation.synthesis_manifest
        if not fully_accepted(output, manifest.accepted_result_ids, manifest.accepted_claim_ids):
            return needs("quality_rejected", (("revised_context_or_supported_request",),))
        return result(ResultKind.MODULE_RESULT, module_result=output)
