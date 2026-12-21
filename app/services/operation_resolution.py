"""Operator-only closure of investigated synchronous, resultless Web receipts.

Never called on dispatch. The investigator must establish process termination,
a complete call inventory and final billing independently, with dispatch drained.
The receipt stays fenced and the existing public outcome is never rewritten.
"""
from uuid import UUID

from sqlalchemy import String, cast, or_, select

from app.llm.monetary_guard import _observed_charge
from app.marketing_copilot.execution_store import ExecutionStore, WORKSPACE_RECEIPT, fingerprint
from app.marketing_copilot.service import identity
from app.models import (
    MarketingRun, ProviderSpendReservation, User, WorkspaceMessage, WorkspaceProviderUsage, WorkspaceResultSnapshot,
)
from app.services.workspace_execution import SCOPE_KEY, WorkspaceScope, require_scope
from app.services.workspace_requests import copilot_payload
from app.services.workspace_results import canonical_hash, snapshot_for


class InvestigationRequired(ValueError):
    """No authoritative proof that this claim can be discarded."""


_MARKER = "reviewed_no_result_v1"


async def _charges(db, scope):
    charges = {}
    evidence = []
    calls = await db.scalars(select(WorkspaceProviderUsage).where(
        WorkspaceProviderUsage.request_id == scope.message_id,
    ).order_by(WorkspaceProviderUsage.call_id).with_for_update().execution_options(populate_existing=True))
    for call in calls:
        if (call.user_id != scope.owner_id or call.project_id != scope.project_id or call.org_id != scope.org_id
                or call.kind != "text" or call.origin_channel != "web" or call.finished_at is None
                or call.image_outputs is not None):
            raise InvestigationRequired()
        cost = await db.get(ProviderSpendReservation, UUID(call.call_id), with_for_update=True, populate_existing=True)
        if (cost is None or cost.call_id.hex != call.call_id or cost.kind != call.kind
                or call.requested_model != cost.model or call.actual_model not in (None, cost.model)
                or cost.charged_microusd is None or cost.charged_microusd > cost.max_microusd):
            raise InvestigationRequired()
        if cost.charged_microusd:
            observation = {"usage": {"input_tokens": call.input_tokens, "output_tokens": call.output_tokens}}
            if (call.state not in {"success", "rejected"} or call.http_status != 200
                    or (call.cached_input_tokens is not None and (
                        call.input_tokens is None or not 0 <= call.cached_input_tokens <= call.input_tokens))
                    or not cost.input_rate or not cost.output_rate
                    or _observed_charge(cost, call.http_status, observation, True) != cost.charged_microusd):
                raise InvestigationRequired()
        elif call.state != "not_sent" or any(value is not None for value in (
            call.http_status, call.actual_model, call.input_tokens, call.output_tokens, call.cached_input_tokens,
        )):
            raise InvestigationRequired()
        charges[call.call_id] = cost.charged_microusd
        evidence.append((call.call_id, call.state, cost.model, cost.max_microusd, cost.charged_microusd,
                         call.input_tokens, call.output_tokens, call.cached_input_tokens, call.actual_model,
                         cost.input_rate, cost.output_rate))
    if not charges:
        # Missing hooks or records cannot prove there was no dispatch.
        raise InvestigationRequired()
    return charges, evidence


async def _evidence(db, message):
    owner, key, revision = message.author_id, message.request_key, message.revision
    receipt = await db.get(MarketingRun, ExecutionStore.workspace_identity(owner, key, revision),
                           with_for_update=True, populate_existing=True)
    if (receipt is None or receipt.user_id != owner or receipt.workflow_type != WORKSPACE_RECEIPT
            or receipt.status != "ambiguous" or not isinstance(receipt.state_json, dict)
            or not message.core_claimed or message.input_json.get("image") is not None
            or not isinstance(message.generation_context, dict) or "aborted" in message.generation_context):
        raise InvestigationRequired()
    state = dict(receipt.state_json)
    state.pop(_MARKER, None)
    if state and (state.get("outcome") != "rejected" or state.keys() - {"outcome", "diagnostic"}):
        raise InvestigationRequired()
    scope = WorkspaceScope.model_validate(message.generation_context.get("scope"))
    payload = copilot_payload(key, message.input_json)
    if (scope.message_id != message.id or scope.owner_id != owner or scope.thread_id != message.thread_id
            or scope.request_key != key or scope.revision != revision
            or receipt.input_json != {SCOPE_KEY: scope.model_dump(mode="json"), "fingerprint": fingerprint(payload)}
            or await snapshot_for(db, message) is not None
            or await db.get(MarketingRun, identity("copilot.run.v1", owner, key)) is not None):
        raise InvestigationRequired()
    charges, evidence = await _charges(db, scope)
    if state and not any(charges.values()):
        raise InvestigationRequired()
    proof = canonical_hash([receipt.input_json, state, evidence])
    return scope, receipt, charges, proof


async def resolve_investigated(db, owner, message_id, *, stopped, reconciled_microusd):
    """Use a fresh operator transaction. Supply independently confirmed final amounts per physical call."""
    if stopped is not True or not isinstance(reconciled_microusd, dict) or any(
        type(amount) is not int for amount in reconciled_microusd.values()
    ):
        raise InvestigationRequired()
    user = await db.get(User, owner, with_for_update=True, populate_existing=True)
    message = await db.get(WorkspaceMessage, message_id, with_for_update=True, populate_existing=True)
    if user is None or user.telegram_id is not None or message is None or message.author_id != owner:
        raise InvestigationRequired()
    scope, receipt, charges, proof = await _evidence(db, message)
    await require_scope(db, owner, scope)
    if charges != reconciled_microusd or receipt.state_json.get(_MARKER, proof) != proof:
        raise InvestigationRequired()
    if _MARKER in receipt.state_json:
        return False
    receipt.state_json = {**receipt.state_json, _MARKER: proof}
    await db.flush()
    return True


async def require_reviewed_claims(db, owner):
    """Revalidate any exception under the same owner lock held by erasure/restore."""
    # If a result appears after investigation, stop on the contradiction
    # instead of using the normal snapshot exemption for that claim.
    reviewed = select(MarketingRun.run_id).where(
        MarketingRun.user_id == owner, MarketingRun.workflow_type == WORKSPACE_RECEIPT,
        MarketingRun.state_json[_MARKER].astext.is_not(None),
        MarketingRun.input_json[SCOPE_KEY]["message_id"].astext == cast(WorkspaceMessage.id, String),
    ).exists()
    snapshot = select(WorkspaceResultSnapshot.id).where(
        WorkspaceResultSnapshot.request_id == WorkspaceMessage.id,
    ).exists()
    unresolved = select(WorkspaceMessage).where(
        WorkspaceMessage.author_id == owner, WorkspaceMessage.core_claimed.is_(True),
        or_(~snapshot, reviewed),
    ).with_for_update().execution_options(populate_existing=True)
    for message in await db.scalars(unresolved):
        _, receipt, _, proof = await _evidence(db, message)
        if receipt.state_json.get(_MARKER) != proof:
            raise InvestigationRequired()
