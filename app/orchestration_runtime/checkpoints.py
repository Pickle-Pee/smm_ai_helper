"""One temporary generation per governed graph job. Never a result read API."""
import asyncio
import base64
from datetime import timedelta, timezone
import json
import os
import re
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import delete, func, select, text

from app.config import settings
from app.llm.monetary_guard import _observed_charge
from app.models import GraphResponseCheckpoint as Checkpoint, ProviderSpendReservation, User, WorkspaceProviderUsage
from app.services.telegram_brand_selection import require_generation_reference
from app.services.workspace_execution import SCOPE_KEY, parse_scope, require_scope, usage_authority
from .retry_policy import RetryGovernanceError

FLAG = "graph_checkpoint_v1"


def cipher(key_id):
    # Dedicated versioned keyring. Never fall back to another service's key.
    try:
        ring = json.loads(settings.GRAPH_CHECKPOINT_KEYS.get_secret_value())
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,48}", key_id):
            raise ValueError
        raw = base64.b64decode(ring[key_id], validate=True)
        if len(raw) != 32:
            raise ValueError
        return AESGCM(raw)
    except (ValueError, KeyError, TypeError):
        raise RetryGovernanceError("checkpoint_key_unavailable") from None


async def authorize(session, run, item):
    if (item.owner_id is None or item.owner_id != run.user_id
            or item.workspace_scope != run.input_json.get(SCOPE_KEY)
            or item.telegram_brand != run.input_json.get("telegram_brand")):
        raise RetryGovernanceError("checkpoint_scope_changed")
    user = await session.get(User, run.user_id)
    if user is None:
        raise RetryGovernanceError("checkpoint_owner_missing")
    if item.workspace_scope is not None:
        await require_scope(session, run.user_id, item.workspace_scope)
    if item.telegram_brand is not None:
        if user.telegram_id != item.telegram_brand["actor"]:
            raise RetryGovernanceError("checkpoint_owner_changed")
        await require_generation_reference(session, user.telegram_id, item.telegram_brand["reference"])


async def ready(session):
    # Validate all mapped fields and permissions even on an empty table.
    await session.execute(select(Checkpoint).limit(0))
    if not await session.scalar(text("""
        SELECT bool_and(has_table_privilege('graph_response_checkpoints', p))
        FROM unnest(ARRAY['INSERT','SELECT','DELETE']) AS p
    """)):
        raise RetryGovernanceError("checkpoint_storage_unavailable")


def binding(row, run, job, receipt, payload):
    # The request is authenticated in memory, never persisted. Timestamps
    # round-trip through timestamptz, independent of the DB session timezone.
    fields = [
        "graph.generation", row.codec, row.key_id, row.job_id, row.call_id,
        run.user_id, run.run_id, run.input_json.get(SCOPE_KEY), run.input_json.get("telegram_brand"),
        job.payload_json, receipt, payload,
        row.created_at.astimezone(timezone.utc).isoformat(),
        row.expires_at.astimezone(timezone.utc).isoformat(),
    ]
    return json.dumps(fields, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def open_response(row, run, job, receipt, payload, now):
    if (row.codec != 1 or len(row.nonce) != 12 or row.created_at > now or row.expires_at <= now
            or row.call_id != receipt["provider_call_id"] or receipt["outcome"] != "success"):
        raise RetryGovernanceError("checkpoint_incompatible")
    try:
        aad = binding(row, run, job, receipt, payload)
        return cipher(row.key_id).decrypt(row.nonce, row.ciphertext, aad).decode()
    except (InvalidTag, UnicodeError, ValueError):
        raise RetryGovernanceError("checkpoint_authentication_failed") from None


async def store(session, run, job, receipt, payload, response, writer):
    if type(response) is not str or not 0 < len(response) <= 131072:
        raise RetryGovernanceError("invalid_checkpoint_response")
    now = await session.scalar(select(func.clock_timestamp()))
    old = await session.get(Checkpoint, job.job_id, with_for_update=True)
    if old is not None:
        if receipt in run.input_json["responses_retry"]["calls"] and open_response(
                old, run, job, receipt, payload, now) == response:
            return False  # Confirmed COMMIT despite a lost ACK.
        raise RetryGovernanceError("checkpoint_conflict")
    key_id, aes = writer
    row = Checkpoint(job_id=job.job_id, call_id=receipt["provider_call_id"], codec=1,
                     nonce=os.urandom(12), key_id=key_id, created_at=now,
                     expires_at=now + timedelta(seconds=settings.GRAPH_CHECKPOINT_TTL_SECONDS))
    row.ciphertext = aes.encrypt(row.nonce, response.encode(), binding(row, run, job, receipt, payload))
    session.add(row)
    return True


async def accounting(session, run, receipt):
    # Never re-enter settlement on replay. A crash before bookkeeping leaves
    # the encrypted evidence available for investigation until its deadline.
    if receipt["guarded"]:
        spend = await session.get(ProviderSpendReservation, UUID(receipt["provider_call_id"]))
        counters = {name: receipt.get(name) for name in ("input_tokens", "output_tokens")}
        if (spend is None or spend.kind != "text" or spend.model != receipt["model"]
                or not spend.charged_microusd or spend.charged_microusd > spend.max_microusd
                or spend.charged_microusd != _observed_charge(
                    spend, receipt["http_status"], {"usage": counters}, sent=True)):
            raise RetryGovernanceError("checkpoint_spend_unconfirmed")
    if receipt["observed"]:
        usage = await session.get(WorkspaceProviderUsage, receipt["provider_call_id"])
        scope = parse_scope(run.input_json[SCOPE_KEY])
        _, channel = usage_authority(scope)
        if (usage is None or usage.state != "success" or usage.finished_at is None or usage.kind != "text"
                or usage.user_id != run.user_id or usage.run_id != run.run_id or usage.origin_channel != channel
                or usage.org_id != scope.org_id or usage.project_id != scope.project_id
                or usage.request_id != scope.message_id or usage.execution_id != receipt["module_execution_id"]
                or usage.requested_model != receipt["model"] or usage.http_status != receipt["http_status"]
                or usage.input_tokens != receipt.get("input_tokens") or usage.output_tokens != receipt.get("output_tokens")
                or usage.cached_input_tokens != receipt.get("cached_tokens")):
            raise RetryGovernanceError("checkpoint_usage_unconfirmed")


async def recover(session, run, job, payload):
    row = await session.get(Checkpoint, job.job_id, with_for_update=True)
    if row is None:
        # reserve() independently fences reserved, unknown and successful calls.
        return None
    calls = [c for c in run.input_json["responses_retry"]["calls"]
             if c["provider_call_id"] == row.call_id and c["node_id"] == job.workflow_step]
    if len(calls) != 1:
        raise RetryGovernanceError("checkpoint_receipt_missing")
    await accounting(session, run, calls[0])
    now = await session.scalar(select(func.clock_timestamp()))
    return open_response(row, run, job, calls[0], payload, now)


async def consume(session, run, item):
    """Delete only in the same transaction that publishes the accepted artifact."""
    await authorize(session, run, item)
    saved = await session.get(Checkpoint, item.job_id, with_for_update=True)
    successes = [c for c in run.input_json["responses_retry"]["calls"]
                 if c["node_id"] == item.node_id and c["outcome"] == "success"]
    if not successes and saved is None:
        return  # Local executor
    if (len(successes) != 1 or saved is None or saved.call_id != successes[0]["provider_call_id"]
            or saved.expires_at <= await session.scalar(select(func.clock_timestamp()))):
        raise RetryGovernanceError("checkpoint_missing_or_expired")
    await accounting(session, run, successes[0])
    await session.delete(saved)


async def purge(sessions):
    """Run periodically even after admissions stop. No receipt is removed."""
    async with sessions() as session, session.begin():
        expired = (select(Checkpoint.job_id).where(Checkpoint.expires_at <= func.now())
                   .order_by(Checkpoint.expires_at).limit(500).with_for_update(skip_locked=True))
        result = await session.execute(delete(Checkpoint).where(Checkpoint.job_id.in_(expired))
                                       .execution_options(synchronize_session=False))
        return result.rowcount


if __name__ == "__main__":
    from app.db import AsyncSessionLocal
    print(asyncio.run(purge(AsyncSessionLocal)))
