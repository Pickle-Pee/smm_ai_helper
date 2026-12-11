"""Revoke restored browser credentials while the restored environment is offline."""
import argparse
import asyncio
import json

from sqlalchemy import func, select, update

from app.db import AsyncSessionLocal
from app.models import AccountLinkChallenge, EmailAuthProof, EmailDeliveryJob, LoginToken, ProviderSpendBudget, WebSession
from app.services.privacy_erasure import reconcile_restored_accounts


async def fence_restored_auth(db) -> dict[str, int]:
    erased_accounts = await reconcile_restored_accounts(db)
    now = await db.scalar(select(func.clock_timestamp()))
    sessions = await db.execute(update(WebSession).where(WebSession.revoked_at.is_(None)).values(revoked_at=now))
    changed = {"web_sessions": sessions.rowcount}
    for model in (LoginToken, EmailAuthProof, AccountLinkChallenge):
        result = await db.execute(update(model).where(model.consumed_at.is_(None)).values(consumed_at=now))
        changed[model.__tablename__] = result.rowcount
    result = await db.execute(update(EmailDeliveryJob)
        .where(EmailDeliveryJob.state.in_(("pending", "preparing", "sending")))
        .values(
            state="unknown", failure="restore_fence", ciphertext=None, lease_until=None,
        ))
    changed["email_delivery_jobs"] = result.rowcount
    result = await db.execute(update(ProviderSpendBudget)
        .where(ProviderSpendBudget.id == 1, ProviderSpendBudget.blocked.is_(False))
        .values(blocked=True))
    changed["provider_spend_budgets"] = result.rowcount
    if erased_accounts:
        changed["erased_restored_accounts"] = erased_accounts
    return changed


async def run():
    async with AsyncSessionLocal.begin() as db:
        counts = await fence_restored_auth(db)
    print(json.dumps(counts, sort_keys=True))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="revoke auth state in the configured restored database")
    if not parser.parse_args().apply:
        parser.error("--apply is required for the restored database")
    asyncio.run(run())
