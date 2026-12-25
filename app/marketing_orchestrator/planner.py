from __future__ import annotations

import hashlib
import json
from dataclasses import fields, is_dataclass, replace
from enum import Enum
from types import MappingProxyType
from typing import Any, Iterable
from urllib.parse import urlsplit

from app.module_registry import ModuleId, ModuleRegistry, ModuleRegistryNotFoundError, ToolCapability

from .contracts import (
    AuthorizedContextFact,
    BlockingQuestion,
    ContextPacket,
    DataSufficiency,
    ExecutionReadiness,
    GraphDependency,
    InputClassification,
    PlanningInputKey,
    PlanningInputRequirement,
    OrchestrationPlan,
    PlanNode,
    PlanningContext,
    PlanningStatus,
    PlanningStopCondition,
    RequestInterpretation,
    ScopedInput,
    StructuralValidity,
)
from .errors import InvalidInterpretationError, UnknownModulePlanningError
from .validation import PlanValidator, SUPPORTED_SCENARIOS


_IMMUTABLE_MAPPING_TYPE = type(MappingProxyType({}))


def _has_explicit_fetch_target(packet):
    """Syntactic source eligibility only; safe fetching remains executor-owned."""
    if ToolCapability.SITE_FETCH not in packet.available_tools:
        return False
    sources = [f for f in (*packet.relevant_project_context, *packet.known_facts)
               if f.input_key is PlanningInputKey.COMPETITOR_OR_CATEGORY_SCOPE
               or (f.input_key is None and f.label == "competitor_url")]
    if len(sources) != 1 or type(sources[0].value) is not str:
        return False
    value = sources[0].value
    try:
        parsed = urlsplit(value)
        parsed.port
        return bool(parsed.scheme in {"http", "https"} and parsed.hostname
                    and parsed.username is None and parsed.password is None
                    and not any(c.isspace() or ord(c) < 32 for c in value))
    except ValueError:
        return False


_POSITIONING_OUTPUTS = {
    ModuleId.MARKET_ANALYSIS: (
        "market_definition", "segments", "audience_findings", "market_opportunities", "research_gaps.",
    ),
    ModuleId.COMPETITOR_ANALYSIS: (
        "competitor_set", "observable_positioning", "offers", "proof", "patterns", "market_gaps", "differentiation_hypotheses.",
    ),
    ModuleId.POSITIONING: (
        "category", "target", "value_proposition", "differentiation", "RTB", "positioning_statement",
        "USP_directions", "offer", "message_hierarchy", "claim_risks", "validation_plan.",
    ),
}

_POSITIONING_INPUTS: dict[str, tuple[PlanningInputRequirement, ...]] = {
    "market_analysis": (
        PlanningInputRequirement(PlanningInputKey.PRODUCT_OR_CATEGORY, InputClassification.REQUIRED, 10, ModuleId.MARKET_ANALYSIS, "new_positioning_v1", "What product or category should the market analysis cover?"),
        PlanningInputRequirement(PlanningInputKey.GEOGRAPHIC_SCOPE, InputClassification.BLOCKING, 20, ModuleId.MARKET_ANALYSIS, "new_positioning_v1", "Which geographic market should the analysis cover?"),
        PlanningInputRequirement(PlanningInputKey.BUSINESS_MODEL, InputClassification.PREFERRED, 30, ModuleId.MARKET_ANALYSIS, "new_positioning_v1", "What business model should the analysis assume?"),
    ),
    "competitor_analysis": (
        PlanningInputRequirement(PlanningInputKey.COMPETITOR_OR_CATEGORY_SCOPE, InputClassification.REQUIRED, 40, ModuleId.COMPETITOR_ANALYSIS, "new_positioning_v1", "Which competitors or category should the competitor analysis cover?"),
        PlanningInputRequirement(PlanningInputKey.OBSERVABLE_EVIDENCE, InputClassification.BLOCKING, 50, ModuleId.COMPETITOR_ANALYSIS, "new_positioning_v1", "What observable competitor evidence is available?"),
        PlanningInputRequirement(PlanningInputKey.TARGET_SEGMENT, InputClassification.PREFERRED, 60, ModuleId.COMPETITOR_ANALYSIS, "new_positioning_v1", "Which target segment should be prioritized?"),
    ),
    "positioning": (
        PlanningInputRequirement(PlanningInputKey.PRODUCT, InputClassification.REQUIRED, 70, ModuleId.POSITIONING, "new_positioning_v1", "What product is being positioned?"),
        PlanningInputRequirement(PlanningInputKey.TARGET_OR_TARGET_HYPOTHESIS, InputClassification.REQUIRED, 80, ModuleId.POSITIONING, "new_positioning_v1", "Who is the target customer or current target hypothesis?"),
        PlanningInputRequirement(PlanningInputKey.CUSTOMER_JOB_OR_NEED, InputClassification.REQUIRED, 90, ModuleId.POSITIONING, "new_positioning_v1", "What customer job or need should the positioning address?"),
        PlanningInputRequirement(PlanningInputKey.RELEVANT_ALTERNATIVE, InputClassification.REQUIRED, 100, ModuleId.POSITIONING, "new_positioning_v1", "What alternative does the customer use today?"),
        PlanningInputRequirement(PlanningInputKey.PRODUCT_TRUTH, InputClassification.BLOCKING, 110, ModuleId.POSITIONING, "new_positioning_v1", "What verified product truth can support the position?"),
        PlanningInputRequirement(PlanningInputKey.EXISTING_PROOF, InputClassification.PREFERRED, 120, ModuleId.POSITIONING, "new_positioning_v1", "What existing proof supports the product claims?"),
    ),
}


def _stable_value(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if type(value) in (dict, _IMMUTABLE_MAPPING_TYPE):
        return {str(key): _stable_value(item) for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))}
    if type(value) in (tuple, list):
        return [_stable_value(item) for item in value]
    if type(value) in (set, frozenset):
        return sorted((_stable_value(item) for item in value), key=lambda item: json.dumps(item, sort_keys=True, ensure_ascii=False))
    if type(value) in (str, int, float, bool) or value is None:
        return value
    if is_dataclass(value):
        return {item.name: _stable_value(getattr(value, item.name)) for item in fields(value)}
    raise InvalidInterpretationError(f"unsupported non-deterministic context value: {type(value).__name__}")


class MarketingOrchestratorPlanner:
    """Side-effect-free planner for approved deterministic scenarios."""

    supported_scenarios = SUPPORTED_SCENARIOS

    def __init__(self, registry: ModuleRegistry | None = None, *, experiments_enabled: bool = True) -> None:
        self._registry = registry or ModuleRegistry.load()
        self._experiments_enabled = experiments_enabled
        self._validator = PlanValidator(self._registry)
        self._registry_fingerprint = self._fingerprint_registry()

    def plan(
        self,
        interpretation: RequestInterpretation,
        context: PlanningContext | None = None,
    ) -> OrchestrationPlan:
        if type(interpretation) is not RequestInterpretation:
            raise InvalidInterpretationError("planner accepts RequestInterpretation only")
        context = context or PlanningContext()
        if type(context) is not PlanningContext:
            raise InvalidInterpretationError("planner accepts PlanningContext only")

        if interpretation.requested_module is not None:
            plan = self._plan_single_module(interpretation, context)
        elif interpretation.scenario_key == "competitive_positioning_v1":
            plan = self._plan_competitive_positioning(interpretation, context)
        elif interpretation.scenario_key == "strategy_builder_v1":
            plan = self._plan_strategy(interpretation, context)
        elif interpretation.scenario_key == "new_positioning_v1":
            plan = self._plan_new_positioning(interpretation, context)
        else:
            plan = self._unsupported_plan(interpretation, context)

        known_keys = frozenset(
            fact.input_key
            for node in plan.nodes
            for fact in (*node.context_packet.relevant_project_context, *node.context_packet.known_facts)
            if fact.input_key is not None
        )
        self._validator.validate(plan, known_input_keys=known_keys)
        return plan

    def _plan_single_module(self, interpretation: RequestInterpretation, context: PlanningContext) -> OrchestrationPlan:
        try:
            descriptor = self._registry.get(interpretation.requested_module)  # type: ignore[arg-type]
        except ModuleRegistryNotFoundError as exc:
            raise UnknownModulePlanningError(str(exc)) from exc
        scenario_key = "explicit_single_module_v1"
        node_id = descriptor.module_id.value.casefold()
        packet = self._context_packet(context, descriptor.module_id, scenario_key, (), interpretation.constraints)
        node = PlanNode(
            node_id=node_id,
            module_id=descriptor.module_id,
            objective=interpretation.decision_goal,
            scoped_inputs=(),
            expected_outputs=descriptor.outputs,
            quality_gate=descriptor.quality_gate,
            context_packet=packet,
        )
        return self._finalize(
            interpretation,
            scenario_key,
            (node,),
            (),
            assumptions=context.assumptions,
            base_limitations=("explicit single-module plan is preliminary; no typed input requirements were supplied",),
        )

    def _plan_new_positioning(self, interpretation: RequestInterpretation, context: PlanningContext) -> OrchestrationPlan:
        scenario_key = "new_positioning_v1"
        definitions = (
            ("market_analysis", ModuleId.MARKET_ANALYSIS, (), "evidence_analysis", True),
            ("competitor_analysis", ModuleId.COMPETITOR_ANALYSIS, (), "evidence_analysis", True),
            ("positioning", ModuleId.POSITIONING, ("competitor_analysis", "market_analysis"), None, False),
        )
        nodes = []
        for node_id, module_id, dependency_refs, parallel_group, parallelizable in definitions:
            descriptor = self._registry.get(module_id)
            packet = self._context_packet(context, module_id, scenario_key, dependency_refs, interpretation.constraints)
            inputs = self._scenario_inputs(node_id, packet)
            nodes.append(
                PlanNode(
                    node_id=node_id,
                    module_id=module_id,
                    objective=self._objective_for(module_id, interpretation),
                    scoped_inputs=inputs,
                    expected_outputs=_POSITIONING_OUTPUTS[module_id],
                    quality_gate=descriptor.quality_gate,
                    dependency_references=dependency_refs,
                    next_if_pass="positioning" if parallelizable else None,
                    next_if_fail="BLOCKING_INPUT_MISSING",
                    parallel_group=parallel_group,
                    parallelizable=parallelizable,
                    context_packet=packet,
                )
            )
        dependencies = (
            GraphDependency("competitor_analysis", "positioning"),
            GraphDependency("market_analysis", "positioning"),
        )
        return self._finalize(
            interpretation,
            scenario_key,
            tuple(nodes),
            dependencies,
            assumptions=context.assumptions,
        )

    def _plan_competitive_positioning(self, interpretation, context):
        scenario = "competitive_positioning_v1"
        nodes = []
        for node_id, module, refs in (
            ("competitor_analysis", ModuleId.COMPETITOR_ANALYSIS, ()),
            ("positioning", ModuleId.POSITIONING, ("competitor_analysis",)),
        ):
            descriptor = self._registry.get(module)
            packet = self._context_packet(context, module, scenario, refs, interpretation.constraints)
            known = self._known_keys(packet)
            # A source is a fetch target, never already collected evidence.
            fetchable = _has_explicit_fetch_target(packet)
            inputs = tuple(ScopedInput(replace(r, scenario_key=scenario,
                               classification=InputClassification.OPTIONAL if (
                                   fetchable and r.key is PlanningInputKey.OBSERVABLE_EVIDENCE
                               ) else r.classification), r.key in known or (
                                   fetchable and r.key is PlanningInputKey.COMPETITOR_OR_CATEGORY_SCOPE))
                           for r in _POSITIONING_INPUTS[node_id])
            nodes.append(PlanNode(
                node_id=node_id, module_id=module, objective=self._objective_for(module, interpretation),
                scoped_inputs=inputs, expected_outputs=_POSITIONING_OUTPUTS[module],
                quality_gate=descriptor.quality_gate, dependency_references=refs,
                next_if_pass="positioning" if not refs else None,
                next_if_fail="BLOCKING_INPUT_MISSING", context_packet=packet,
            ))
        return self._finalize(interpretation, scenario, tuple(nodes),
                              (GraphDependency("competitor_analysis", "positioning"),),
                              assumptions=context.assumptions)

    def _plan_strategy(self, interpretation, context):
        from .strategy import (
            EXPERIMENTS_DISABLED, SCENARIO, REQUIRED_KEYS, MARKET_KEYS, key, nonempty, normalize_competitors, scoped_packet,
        )
        from .contracts import Sensitivity
        # Interpretations may contain an explicit goal; UNSPECIFIED is never context.
        all_facts = (*context.project_context, *context.known_facts)
        if interpretation.business_goal != "UNSPECIFIED" and not any(key(f) == "business_goal" for f in all_facts):
            context = replace(context, known_facts=(*context.known_facts, AuthorizedContextFact(
                "strategy.business.goal", "business_goal", interpretation.business_goal,
                input_key=PlanningInputKey.BUSINESS_GOAL, source="explicit request business goal",
                scenario_relevance=frozenset({SCENARIO}))))
        research_facts = tuple(f for f in (*context.project_context, *context.known_facts)
            if f.authorized and f.sensitivity is not Sensitivity.SECRET and nonempty(f.value)
            and (SCENARIO in f.scenario_relevance or
                 (key(f) == "competitor_urls" and ModuleId.COMPETITOR_ANALYSIS in f.module_relevance) or
                 (key(f) in MARKET_KEYS and ModuleId.MARKET_ANALYSIS in f.module_relevance)))
        urls = []
        for fact in research_facts:
            if key(fact) == "competitor_urls":
                if type(fact.value) is not tuple:
                    raise InvalidInterpretationError("competitor_urls must be an explicit list")
                urls.extend(fact.value)
        try:
            competitors = normalize_competitors(urls)
        except ValueError as exc:
            raise InvalidInterpretationError("invalid bounded competitor_urls") from exc
        market = any(key(f) in MARKET_KEYS for f in research_facts)
        definitions = ([("market_analysis", ModuleId.MARKET_ANALYSIS, None)] if market else [])
        definitions += [(f"competitor_analysis_{i}", ModuleId.COMPETITOR_ANALYSIS, url)
                        for i, url in enumerate(competitors, 1)]
        roots = tuple(d[0] for d in definitions)
        definitions += [("positioning", ModuleId.POSITIONING, None), ("virtual_cmo", ModuleId.VIRTUAL_CMO, None)]
        tail = [("positioning", "virtual_cmo")]
        if self._experiments_enabled:
            definitions.append(("experiments", ModuleId.EXPERIMENTS, None))
            tail.append(("virtual_cmo", "experiments"))
        if (interpretation.ready_post_requested or interpretation.audience_message_count is not None
                or interpretation.post_variant_count is not None or interpretation.visual_brief is not None):
            definitions.append(("creator", ModuleId.CREATOR, None))
            tail.append(("virtual_cmo", "creator"))
        edges = tuple(GraphDependency(a, b) for a, b in sorted(
            [(r, "positioning") for r in roots] + tail, key=lambda e: (e[1], e[0])))
        nodes = []
        for node_id, module, url in definitions:
            descriptor = self._registry.get(module)
            packet = scoped_packet(self, context, module, interpretation, competitor=url)
            known = {key(f) for f in (*packet.known_facts, *packet.relevant_project_context)}
            required = REQUIRED_KEYS[1:] if module is ModuleId.POSITIONING else (
                ("business_goal", "product") if module is ModuleId.VIRTUAL_CMO else ())
            inputs = tuple(ScopedInput(PlanningInputRequirement(PlanningInputKey(k), InputClassification.REQUIRED,
                i, module, SCENARIO, "Supply " + k), k in known) for i, k in enumerate(required))
            objective = self._objective_for(module, interpretation)
            if module is ModuleId.CREATOR:
                copy = interpretation.public_copy_task or interpretation.requested_output
                if interpretation.visual_brief is not None:
                    objective = f"Deliver the requested text-only visual brief: {interpretation.visual_brief}"
                    if interpretation.ready_post_requested or interpretation.post_variant_count or interpretation.audience_message_count:
                        objective += f"\nAlso write the actual requested copy: {copy}"
                elif interpretation.audience_message_count is None:
                    objective = f"Write the ready-to-publish post requested in: {copy}"
                else:
                    objective = f"Write the requested separate audience messages: {interpretation.requested_output}"
            if module is ModuleId.VIRTUAL_CMO and (
                interpretation.forward_requested_deliverables or interpretation.calendar_weeks is not None
                or interpretation.ready_post_requested or interpretation.audience_message_count is not None
                or interpretation.funnel_report or interpretation.qualified_lead_definition_requested
            ):
                objective += "\nRequested strategy deliverables: " + interpretation.requested_output
            if module is ModuleId.VIRTUAL_CMO and interpretation.audience_segment_count is not None:
                objective += f"\nExplicit request: propose {interpretation.audience_segment_count} segments."
            nodes.append(PlanNode(node_id, module, objective, inputs,
                descriptor.outputs, descriptor.quality_gate,
                dependency_references=tuple(e.upstream_node_id for e in edges if e.downstream_node_id == node_id),
                parallel_group="strategy_research" if node_id in roots else None,
                parallelizable=node_id in roots, context_packet=packet))
        limitations = (() if market else ("market_research_not_supplied",)) + (
            () if competitors else ("competitor_research_not_supplied",))
        cmo = next(n for n in nodes if n.module_id is ModuleId.VIRTUAL_CMO)
        if not any(key(f) in {"economics", "unit_economics"} for f in
                   (*cmo.context_packet.known_facts, *cmo.context_packet.relevant_project_context)):
            limitations += ("economics_unavailable",)
        if not self._experiments_enabled:
            limitations += (EXPERIMENTS_DISABLED,)
        return self._finalize(interpretation, SCENARIO, tuple(nodes), edges,
                              assumptions=context.assumptions, base_limitations=limitations)

    def _unsupported_plan(self, interpretation: RequestInterpretation, context: PlanningContext) -> OrchestrationPlan:
        scenario_key = interpretation.scenario_key or ""
        return OrchestrationPlan(
            plan_id=self._plan_id(interpretation, scenario_key, (), ()),
            scenario_key=scenario_key,
            nodes=(),
            dependencies=(),
            structural_validity=StructuralValidity.INVALID,
            data_sufficiency=DataSufficiency.INSUFFICIENT,
            planning_status=PlanningStatus.UNSUPPORTED,
            execution_readiness=ExecutionReadiness.PLANNING_ONLY,
            limitations=(f"unsupported planning scenario: {scenario_key}",),
            assumptions=context.assumptions,
            stop_condition=PlanningStopCondition.UNSUPPORTED_SCENARIO,
        )

    def _finalize(
        self,
        interpretation: RequestInterpretation,
        scenario_key: str,
        nodes: tuple[PlanNode, ...],
        dependencies: tuple[GraphDependency, ...],
        assumptions: tuple[str, ...] = (),
        base_limitations: tuple[str, ...] = (),
    ) -> OrchestrationPlan:
        questions: list[BlockingQuestion] = []
        limitations: list[str] = list(base_limitations)
        seen_questions: set[str] = set()
        for node in nodes:
            for item in node.scoped_inputs:
                if item.present:
                    continue
                if item.classification in {InputClassification.REQUIRED, InputClassification.BLOCKING}:
                    key = item.key.casefold()
                    if key not in seen_questions and len(questions) < (6 if scenario_key == "strategy_builder_v1" else 3):
                        seen_questions.add(key)
                        questions.append(
                            BlockingQuestion(
                                item.requirement.key,
                                item.requirement.question_template,
                                node.node_id,
                            )
                        )
                else:
                    limitations.append(f"{node.node_id}: missing {item.classification.value.casefold()} input {item.key}")
        questions_tuple = tuple(questions)
        limitations_tuple = tuple(dict.fromkeys(limitations))
        blocked = bool(questions_tuple)
        if blocked:
            sufficiency = DataSufficiency.INSUFFICIENT
        elif limitations_tuple:
            sufficiency = DataSufficiency.PARTIAL
        else:
            sufficiency = DataSufficiency.SUFFICIENT
        return OrchestrationPlan(
            plan_id=self._plan_id(interpretation, scenario_key, nodes, dependencies),
            scenario_key=scenario_key,
            nodes=nodes,
            dependencies=dependencies,
            structural_validity=StructuralValidity.VALID,
            data_sufficiency=sufficiency,
            planning_status=PlanningStatus.BLOCKED if blocked else PlanningStatus.VALIDATED,
            execution_readiness=ExecutionReadiness.PLANNING_ONLY,
            blocking_questions=questions_tuple,
            limitations=limitations_tuple,
            assumptions=assumptions,
            stop_condition=PlanningStopCondition.BLOCKING_INPUT_MISSING if blocked else PlanningStopCondition.PLAN_COMPLETE,
        )

    def _context_packet(
        self,
        context: PlanningContext,
        module_id: ModuleId,
        scenario_key: str,
        dependency_refs: tuple[str, ...],
        request_constraints: tuple[str, ...],
    ) -> ContextPacket:
        relevant_project = self._relevant_facts(context.project_context, module_id, scenario_key)
        known = self._relevant_facts(context.known_facts, module_id, scenario_key)
        upstream = tuple(sorted(
            (item for item in context.upstream_findings if item.producer_node_id in dependency_refs),
            key=lambda item: (
                item.producer_node_id,
                item.key,
                json.dumps(_stable_value(item), ensure_ascii=False, sort_keys=True, separators=(",", ":")),
            ),
        ))
        evidence = tuple(
            dict.fromkeys(
                item for fact in (*relevant_project, *known) for item in fact.evidence
            )
        )
        confidences = {fact.confidence for fact in (*relevant_project, *known) if fact.confidence}
        confidence = min(confidences) if confidences else 0.0
        return ContextPacket(
            relevant_project_context=relevant_project,
            known_facts=known,
            upstream_findings=upstream,
            evidence=evidence,
            assumptions=tuple(sorted(dict.fromkeys(context.assumptions))),
            confidence=confidence,
            constraints=tuple(sorted(dict.fromkeys((*request_constraints, *context.constraints)))),
            available_tools=context.available_tools,
        )

    @staticmethod
    def _relevant_facts(
        facts: Iterable[AuthorizedContextFact], module_id: ModuleId, scenario_key: str
    ) -> tuple[AuthorizedContextFact, ...]:
        selected = [
            fact for fact in facts
            if fact.authorized and (module_id in fact.module_relevance or scenario_key in fact.scenario_relevance)
        ]
        return tuple(sorted(
            selected,
            key=lambda fact: (
                fact.fact_id,
            ),
        ))

    @staticmethod
    def _known_keys(packet: ContextPacket) -> frozenset[PlanningInputKey]:
        return frozenset(
            fact.input_key
            for fact in (*packet.relevant_project_context, *packet.known_facts)
            if fact.input_key is not None
        )

    def _scenario_inputs(self, node_id: str, packet: ContextPacket) -> tuple[ScopedInput, ...]:
        known = self._known_keys(packet)
        return tuple(
            ScopedInput(requirement, requirement.key in known)
            for requirement in _POSITIONING_INPUTS[node_id]
        )

    def _plan_id(
        self,
        interpretation: RequestInterpretation,
        scenario_key: str,
        nodes: tuple[PlanNode, ...],
        dependencies: tuple[GraphDependency, ...],
    ) -> str:
        meaning = _stable_value(interpretation)
        # New deliverables affect graph identity through the resulting nodes and context.
        for field in ("ready_post_requested", "calendar_weeks", "funnel_report", "qualified_lead_definition_requested",
                      "audience_message_count", "forward_requested_deliverables", "resource_limits",
                      "strategy_requirements", "strategy_schedule", "post_variant_count", "visual_brief",
                      "audience_segment_count", "public_copy_task", "hypothesis_count", "calendar_layout"):
            meaning.pop(field)
        payload = {
            "interpretation": meaning,
            "graph": {
                "nodes": [
                    {
                        "node": self._node_identity(node),
                    }
                    for node in nodes
                ],
                "dependencies": _stable_value(dependencies),
            },
            "registry_version": self._registry.version,
            "registry_fingerprint": self._registry_fingerprint,
            "scenario_key": scenario_key,
        }
        canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    @staticmethod
    def _node_identity(node: PlanNode) -> dict[str, Any]:
        packet = node.context_packet
        facts = (*packet.relevant_project_context, *packet.known_facts)
        return {
            "node_id": node.node_id,
            "module_id": node.module_id.value,
            "objective": node.objective,
            "scoped_inputs": _stable_value(node.scoped_inputs),
            "expected_outputs": node.expected_outputs,
            "quality_gate": node.quality_gate,
            "dependency_references": node.dependency_references,
            "next_if_pass": node.next_if_pass,
            "next_if_fail": node.next_if_fail,
            "parallel_group": node.parallel_group,
            "parallelizable": node.parallelizable,
            "context": {
                "facts": [
                    {"fact_id": fact.fact_id, "input_key": fact.input_key.value if fact.input_key else None, "value": _stable_value(fact.value)}
                    for fact in sorted(facts, key=lambda item: item.fact_id)
                ],
                "upstream_findings": _stable_value(packet.upstream_findings),
                "assumptions": packet.assumptions,
                "constraints": packet.constraints,
                "available_tools": _stable_value(packet.available_tools),
            },
        }

    def _fingerprint_registry(self) -> str:
        payload = [
            {
                "module_id": item.module_id.value,
                "outputs": item.outputs,
                "quality_gate": item.quality_gate,
                "aliases": item.aliases,
                "availability": item.availability_status.value,
                "execution_binding": item.execution_binding is not None,
            }
            for item in self._registry.descriptors
        ]
        canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    @staticmethod
    def _objective_for(module_id: ModuleId, interpretation: RequestInterpretation) -> str:
        if module_id is ModuleId.MARKET_ANALYSIS:
            return f"Establish market and audience evidence for {interpretation.decision_goal}"
        if module_id is ModuleId.COMPETITOR_ANALYSIS:
            return f"Establish competitor and alternative evidence for {interpretation.decision_goal}"
        return interpretation.decision_goal
