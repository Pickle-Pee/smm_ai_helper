"""Pure, fail-closed compilation; no persistence or executor invocation."""
from dataclasses import replace
import re

from app.marketing_orchestrator.contracts import (
    OrchestrationPlan, PlanningStatus, PlanningStopCondition, Sensitivity, StructuralValidity,
)
from app.marketing_orchestrator.validation import PlanValidator
from app.module_registry import (
    EXECUTION_REGISTRY_VERSIONS, HYPOTHESIS_REGISTRY_VERSION, INTELLIGENCE_REGISTRY_VERSION,
    ModuleAvailabilityStatus, ModuleId, ModuleRegistry,
)
from app.module_execution.contracts import MODULE_EXECUTION_CONTRACT_VERSION
from .contracts import CompiledExecutionNode, CompiledExecutionPlan, EXECUTABLE_SCENARIOS, PLAN_SCHEMA, validate_identity
from .contracts import (CompiledExecutionPlanV2, CompiledExecutionNodeV2, CompiledDependency,
                        NodeFailureMode, DependencyMode, PLAN_SCHEMA_V2, optional)
from .errors import CompilationError, RuntimeContractError
from .serialization import bounded, fingerprint


# Persisted strategy versions retain their own first-party input contracts.
_STRATEGY_KEYS_BY_REGISTRY = {
    INTELLIGENCE_REGISTRY_VERSION: (
        "business_goal", "product", "target_or_target_hypothesis", "customer_job_or_need",
        "relevant_alternative", "product_truth",
    ),
    HYPOTHESIS_REGISTRY_VERSION: (
        "business_goal", "product", "target_or_target_hypothesis", "product_truth",
    ),
}


def _canonical_metadata(descriptor, registry_version, baseline):
    metadata = replace(descriptor, availability_status=ModuleAvailabilityStatus.METADATA_ONLY,
                       execution_binding=None)
    if registry_version == HYPOTHESIS_REGISTRY_VERSION and descriptor.module_id is ModuleId.POSITIONING:
        # Only the new canonical POSITIONING inputs may depart from the foundation.
        approved = ModuleRegistry.load(HYPOTHESIS_REGISTRY_VERSION).get(ModuleId.POSITIONING)
        if metadata.inputs != approved.inputs:
            raise CompilationError("descriptor input metadata mismatch")
        metadata = replace(metadata, inputs=baseline.get(ModuleId.POSITIONING).inputs)
    if metadata != baseline.get(descriptor.module_id):
        raise CompilationError("descriptor metadata mismatch")


def _binding(node, registry, executors=None):
    descriptor = registry.get(node.module_id)
    if descriptor.availability_status is not ModuleAvailabilityStatus.EXECUTION_BOUND or descriptor.execution_binding is None:
        raise CompilationError("module has no execution binding")
    binding = descriptor.execution_binding
    if binding != node.binding or binding.contract_version != MODULE_EXECUTION_CONTRACT_VERSION:
        raise CompilationError("execution binding mismatch")
    if not node.expected_outputs or len(set(node.expected_outputs)) != len(node.expected_outputs) or not set(node.expected_outputs) <= set(descriptor.outputs):
        raise CompilationError("incompatible expected outputs")
    if executors is not None:
        executor = executors.resolve(binding.executor_key)
        if executor.module_id is not node.module_id or executor.contract_version != binding.contract_version:
            raise CompilationError("executor metadata mismatch")


def validate_compiled_plan(plan, executors=None):
    if type(plan) not in (CompiledExecutionPlan, CompiledExecutionPlanV2):
        raise RuntimeContractError("unsupported compiled plan")
    if (type(plan), plan.schema_version) not in {(CompiledExecutionPlan, PLAN_SCHEMA), (CompiledExecutionPlanV2, PLAN_SCHEMA_V2)} or plan.registry_version not in EXECUTION_REGISTRY_VERSIONS:
        raise RuntimeContractError("unsupported compiled plan")
    if plan.scenario_key not in EXECUTABLE_SCENARIOS:
        raise CompilationError("scenario is not authorized for execution")
    if not re.fullmatch(r"[0-9a-f]{64}", plan.source_plan_id):
        raise RuntimeContractError("invalid plan identity")
    if type(plan.nodes) is not tuple or not 1 <= len(plan.nodes) <= 32 or type(plan.dependencies) is not tuple:
        raise RuntimeContractError("invalid bounded graph")
    registry = ModuleRegistry.load(plan.registry_version)
    ids = [n.node_id for n in plan.nodes]
    if len(set(ids)) != len(ids):
        raise RuntimeContractError("duplicate nodes")
    edges = [(e.upstream_node_id, e.downstream_node_id) for e in plan.dependencies]
    if len(set(edges)) != len(edges) or any(a not in ids or b not in ids for a, b in edges):
        raise RuntimeContractError("invalid edges")
    seen = set()
    for node in plan.nodes:
        validate_identity("validation", 1, node.node_id)
        refs = tuple(a for a, b in edges if b == node.node_id)
        if refs != node.dependency_node_ids or not set(refs) <= seen:
            raise RuntimeContractError("cycle, unordered graph or dependency mismatch")
        if not node.objective.strip():
            raise RuntimeContractError("empty objective")
        facts = (*node.context_packet.known_facts, *node.context_packet.relevant_project_context)
        if any(f.sensitivity is Sensitivity.SECRET or not f.authorized for f in facts):
            raise CompilationError("inline secret or unauthorized context is not persistable")
        if any(f.producer_node_id not in refs for f in node.context_packet.upstream_findings):
            raise CompilationError("unscoped upstream finding")
        _binding(node, registry, executors)
        seen.add(node.node_id)
    if plan.scenario_key == "competitive_positioning_v1" and (
        [(n.node_id, n.module_id) for n in plan.nodes] != [
            ("competitor_analysis", ModuleId.COMPETITOR_ANALYSIS), ("positioning", ModuleId.POSITIONING)
        ] or edges != [("competitor_analysis", "positioning")]
    ):
        raise CompilationError("invalid competitive-positioning topology")
    if plan.scenario_key == "explicit_single_module_v1" and (len(plan.nodes) != 1 or edges):
        raise CompilationError("invalid single-module topology")
    if plan.scenario_key == "strategy_builder_v1":
        from app.marketing_orchestrator.strategy import external_research_nodes, strategy_topology, key, nonempty
        if type(plan) is not CompiledExecutionPlanV2 or plan.registry_version not in _STRATEGY_KEYS_BY_REGISTRY:
            raise CompilationError("strategy requires approved strategy Registry and compiled v2")
        if not set(plan.limitations) <= {"market_research_not_supplied", "competitor_research_not_supplied",
                                         "economics_unavailable", "experiments_disabled"}:
            raise CompilationError("unknown strategy planning limitation")
        strategy_topology(plan.nodes, plan.dependencies, plan.limitations)
        research_nodes = external_research_nodes(plan.nodes)
        for node in plan.nodes:
            required = node.module_id in {ModuleId.POSITIONING, ModuleId.VIRTUAL_CMO, ModuleId.CREATOR}
            if optional(node) == required and node.node_id not in research_nodes:
                raise CompilationError("invalid strategy failure policy")
            expected = _STRATEGY_KEYS_BY_REGISTRY[plan.registry_version][1:] if node.module_id is ModuleId.POSITIONING else (
                ("business_goal", "product") if node.module_id is ModuleId.VIRTUAL_CMO else ())
            known = {key(f) for f in (*node.context_packet.known_facts, *node.context_packet.relevant_project_context) if nonempty(f.value)}
            if not set(expected) <= known or node.context_packet.upstream_findings:
                raise CompilationError("invalid strategy first-party context or upstream findings")
        optional_nodes = {node.node_id for node in plan.nodes if optional(node)}
        for edge in plan.dependencies:
            expected = (DependencyMode.OPTIONAL_CONTRIBUTOR
                        if edge.downstream_node_id == "positioning" and edge.upstream_node_id in optional_nodes
                        else DependencyMode.HARD)
            if edge.mode is not expected:
                raise CompilationError("invalid strategy dependency policy")
    elif type(plan) is CompiledExecutionPlanV2:
        raise CompilationError("v2 policy is not authorized for this scenario")
    raw = bounded(plan)
    claimed = raw.pop("execution_fingerprint")
    if claimed != fingerprint(raw):
        raise RuntimeContractError("compiled plan fingerprint mismatch")


class PlanCompiler:
    def __init__(self, registry: ModuleRegistry, executors):
        self.registry, self.executors = registry, executors

    def compile(self, plan: OrchestrationPlan, *, required_research: frozenset[str] = frozenset()
                ) -> CompiledExecutionPlan | CompiledExecutionPlanV2:
        try:
            return self._compile(plan, required_research)
        except (ValueError, LookupError, TypeError) as exc:
            raise CompilationError("plan is not eligible for execution") from exc

    def _compile(self, plan, required_research):
        if self.registry.version not in EXECUTION_REGISTRY_VERSIONS:
            raise CompilationError("explicit approved execution Registry required")
        if type(plan) is not OrchestrationPlan or (
            plan.planning_status is not PlanningStatus.VALIDATED
            or plan.structural_validity is not StructuralValidity.VALID
            or plan.blocking_questions or plan.stop_condition is not PlanningStopCondition.PLAN_COMPLETE
        ):
            raise CompilationError("source plan is not validated")
        if plan.scenario_key not in EXECUTABLE_SCENARIOS:
            raise CompilationError("scenario is not authorized for execution")
        if plan.scenario_key == "strategy_builder_v1" and self.registry.version not in _STRATEGY_KEYS_BY_REGISTRY:
            raise CompilationError("strategy requires approved strategy Registry")
        baseline = ModuleRegistry.load("1.0.0")
        PlanValidator(baseline).validate(plan)
        if required_research:
            from app.marketing_orchestrator.strategy import SCENARIO, external_research_nodes
            if plan.scenario_key != SCENARIO or not required_research <= external_research_nodes(plan.nodes):
                raise CompilationError("required research needs a scoped external source")
        nodes = []
        for node in plan.nodes:
            descriptor = self.registry.get(node.module_id)
            _canonical_metadata(descriptor, self.registry.version, baseline)
            if node.quality_gate != descriptor.quality_gate:
                raise CompilationError("quality gate metadata mismatch")
            if any(not i.present and i.classification.value in {"REQUIRED", "BLOCKING"} for i in node.scoped_inputs):
                raise CompilationError("missing blocking input")
            node_type = CompiledExecutionNodeV2 if plan.scenario_key == "strategy_builder_v1" else CompiledExecutionNode
            required = node.module_id in {ModuleId.POSITIONING, ModuleId.VIRTUAL_CMO, ModuleId.CREATOR} or node.node_id in required_research
            policy = {}
            if node_type is CompiledExecutionNodeV2:
                policy["failure_mode"] = NodeFailureMode.REQUIRED if required else NodeFailureMode.OPTIONAL
            compiled = node_type(node.node_id, node.module_id, node.objective, node.expected_outputs,
                                             node.context_packet, node.dependency_references, descriptor.execution_binding, **policy)
            _binding(compiled, self.registry, self.executors)
            nodes.append(compiled)
        if plan.scenario_key == "strategy_builder_v1":
            compiled = CompiledExecutionPlanV2(PLAN_SCHEMA_V2, plan.plan_id, plan.scenario_key, self.registry.version,
                tuple(nodes), tuple(CompiledDependency(e.upstream_node_id, e.downstream_node_id,
                    DependencyMode.OPTIONAL_CONTRIBUTOR
                    if e.downstream_node_id == "positioning" and e.upstream_node_id not in required_research
                    else DependencyMode.HARD)
                    for e in plan.dependencies), "", plan.limitations)
        else:
            compiled = CompiledExecutionPlan(PLAN_SCHEMA, plan.plan_id, plan.scenario_key, self.registry.version,
                                             tuple(nodes), plan.dependencies, "")
        raw = bounded(compiled)
        raw.pop("execution_fingerprint")
        compiled = replace(compiled, execution_fingerprint=fingerprint(raw))
        validate_compiled_plan(compiled, self.executors)
        return compiled
