"""Adapt proposals to existing planning contracts without invoking the planner."""
from dataclasses import astuple

from app.marketing_orchestrator import PlanningContext, PlanningInputKey, RequestInterpretation, Sensitivity
from app.module_registry import ModuleId
from app.marketing_orchestrator.strategy import (
    explicit_audience_message_count, explicit_audience_segment_count, explicit_creator_deliverables,
    explicitly_requests_lead_definition, parse_calendar_weeks,
)
from app.marketing_tools.actual_funnel import analyze_actual_funnel, comparable_weekday_checks
from app.marketing_tools.strategy_resources import strategy_resource_limits

from .contracts import CopilotContractError, ExecutionDecision, ExecutionMode
from .strategy_evidence import ResolvedStrategyEvidence


def explicit_calendar_weeks(intent):
    """Match the quoted horizon to the semantic deliverable, not the goal or baseline."""
    weeks = parse_calendar_weeks(intent.calendar_horizon)
    return weeks if weeks == parse_calendar_weeks(intent.requested_output) else None


class OrchestratorAdapter:
    def adapt(self, decision: ExecutionDecision, context: PlanningContext, *,
              message: str = "", strategy_evidence: ResolvedStrategyEvidence | None = None
              ) -> tuple[RequestInterpretation, PlanningContext]:
        if type(decision) is not ExecutionDecision or type(context) is not PlanningContext:
            raise CopilotContractError("Adapter requires ExecutionDecision and resolved PlanningContext")
        decision = ExecutionDecision.model_validate(decision)
        if decision.mode not in {ExecutionMode.SINGLE_MODULE, ExecutionMode.WORKFLOW}:
            raise CopilotContractError("Conversation/direct-tool proposals do not have an Orchestrator selector")
        intent = decision.intent
        constraints = (*intent.constraints, *context.constraints)
        assumptions = context.assumptions
        business_goal = intent.business_goal
        if business_goal is None:
            scenario = decision.scenario_key or "explicit_single_module_v1"
            # Strategy's required goal consumer also permits module-scoped input.
            goal_module = ModuleId.VIRTUAL_CMO if scenario == "strategy_builder_v1" else decision.module_id
            # Resolution already owns layer precedence and presence masks. Carry
            # only an existing typed goal verbatim; labels/excerpts in other slots
            # and decision_goal are not permission to infer a commercial objective.
            business_goal = next((
                fact.value for fact in (*context.project_context, *context.known_facts)
                if fact.input_key is PlanningInputKey.BUSINESS_GOAL
                and fact.authorized and fact.sensitivity is not Sensitivity.SECRET
                and fact.source and type(fact.value) is str and fact.value.strip()
                and (scenario in fact.scenario_relevance or goal_module in fact.module_relevance)
            ), None)
        if business_goal is None:
            # Legacy interpretation requires non-empty business_goal; preserve absence
            # explicitly instead of fabricating a commercial objective.
            business_goal = "UNSPECIFIED"
            assumptions += ("Business goal was not supplied; no business objective is inferred.",)
        if intent.external_evidence_required:
            constraints += ("External evidence is required; supplied references are not verified evidence.",)
        if intent.provided_urls or intent.source_references:
            # References remain in decision.intent until a caller resolves/authorizes
            # them. Do not promote arbitrary reference text to facts or instructions.
            constraints += ("Request references require caller resolution and authorization before use as evidence.",)
        strategy = decision.scenario_key == "strategy_builder_v1"
        funnel_report = ()
        if strategy:
            funnel_report = comparable_weekday_checks(message)
            if intent.funnel_metrics:
                funnel_report += tuple(analyze_actual_funnel(intent.actual_funnel, dict.fromkeys(intent.funnel_metrics)))
        weeks = explicit_calendar_weeks(intent) if strategy else None
        limits = ()
        requirements = ()
        schedule = ()
        requested_output = intent.requested_output
        if strategy and strategy_evidence is not None:
            weeks = strategy_evidence.resources.calendar_weeks or weeks
            limits = strategy_evidence.report(intent.actual_funnel)
            requirements = tuple(dict.fromkeys(deliverable.kind for deliverable in strategy_evidence.deliverables))
            budget = strategy_evidence.resources.budget
            if budget is not None and budget[0] == 0:
                # A zero allocation is already reported. Do not instruct the
                # strategist to choose paid uses or create paid stages.
                requirements = tuple(kind for kind in requirements if kind != "budget_allocation")
                constraints += ("Платное продвижение исключено. Используйте только бесплатные действия.",)
            excerpts = tuple(dict.fromkeys(item.source for item in strategy_evidence.deliverables))
            if excerpts:
                requested_output += "\nExplicit user deliverables:\n" + "\n".join(excerpts)
            if limits:
                requirements = ("resources", *requirements)
            schedule_terms = astuple(strategy_evidence.schedule(intent.actual_funnel, requirements))
            if any(value is not None for value in schedule_terms):
                schedule = schedule_terms
        elif strategy:
            limits = strategy_resource_limits(message, calendar_weeks=weeks, actual_funnel=intent.actual_funnel)
        introductory_message, variants, brief = explicit_creator_deliverables(message) if strategy else (False, None, None)
        audience_messages = explicit_audience_message_count(message) if strategy else None
        interpretation = RequestInterpretation(
            requested_output=requested_output, decision_goal=intent.decision_goal,
            business_goal=business_goal, intent=intent.kind.value, object=intent.subject,
            depth=decision.mode.value, mode="PLANNING_ONLY", constraints=constraints,
            requested_module=decision.module_id, scenario_key=decision.scenario_key,
            ready_post_requested=strategy and (intent.ready_post_requested or introductory_message),
            post_variant_count=variants if audience_messages is None else None, visual_brief=brief,
            calendar_weeks=weeks, resource_limits=limits, strategy_requirements=requirements,
            strategy_schedule=schedule,
            funnel_report=funnel_report,
            forward_requested_deliverables=(decision.scenario_key == "strategy_builder_v1" and bool(message.strip())),
            audience_message_count=audience_messages,
            audience_segment_count=explicit_audience_segment_count(message) if strategy else None,
            qualified_lead_definition_requested=(decision.scenario_key == "strategy_builder_v1"
                                                 and explicitly_requests_lead_definition(message)),
        )
        resolved = PlanningContext(
            project_context=context.project_context, known_facts=context.known_facts,
            upstream_findings=context.upstream_findings, assumptions=assumptions,
            constraints=constraints, available_tools=context.available_tools,
        )
        return interpretation, resolved
