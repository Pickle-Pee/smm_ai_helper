"""Private, bounded metadata for failed attempts. Never serialize exception text."""
from app.module_registry import ModuleId
from app.prompts.expert_core import EXPERT_CORE_VERSION

from ..contracts import MODULE_EXECUTION_CONTRACT_VERSION, POSITIONING_REVIEW_CONTRACT
from .common import ResultContractError, SemanticRule, StatementSemanticsError


def rejection(module, stage, category, rule, contract, *, response=True, prompt=EXPERT_CORE_VERSION):
    return dict(schema="rejection.v1", stage=stage, module=module, category=category,
                reason_code=category, failed_rule=rule, contract_version=contract,
                expert_core_version=prompt, provider_response=response, accepted_result=False)


def executor_rejection(exc):
    module = exc.module_id.value if isinstance(exc.module_id, ModuleId) else "unknown"
    rule = exc.stage.value
    if isinstance(exc, StatementSemanticsError):
        rule = exc.rule.value
    elif isinstance(exc, ResultContractError):
        rule = exc.failure_rule.value
    elif type(exc._semantic_rule) is SemanticRule:
        rule = exc._semantic_rule.value
    elif exc.wire_rule:
        rule = exc.wire_rule.value
    return rejection(module, "executor", exc.stage.value, rule, MODULE_EXECUTION_CONTRACT_VERSION)


def positioning_rejection(checkpoint):
    decision = checkpoint.get("decision", {})
    if not decision:
        if "draft" not in checkpoint:
            return None
        rule = "review_not_completed"
    elif decision.get("status") == "verified":
        return None
    else:
        # Only server verdicts from verify_claim_review are eligible.
        reasons = {f.get("reason") for f in decision.get("findings", ())}
        rule = next((value for value in (
            "required_follow_up", "no_exact_eligible_assertion", "claim_kind_mismatch",
            "unverified_factual_premise", "review_rejected",
        ) if value in reasons), None)
        if not rule:
            if decision.get("reason") == "claim_text_coverage":
                rule = "claim_text_coverage"
            elif decision.get("reason") == "invalid_claim_review":
                rule = "invalid_claim_review"
            elif decision.get("assessment") == "REJECT":
                rule = "review_veto"
            elif False in decision.get("output_fulfillment", {}).values():
                rule = "output_unfulfilled"
            else:
                rule = "incomplete_review"
    contract = "scoped_verdicts.v5" if decision.get("contract") == "scoped_verdicts.v5" else POSITIONING_REVIEW_CONTRACT
    return rejection("POSITIONING", "review", "claim_review", rule, contract,
                     response=True if "verification" in checkpoint else None, prompt=None)
