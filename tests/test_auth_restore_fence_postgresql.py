import asyncio
from uuid import uuid4

import pytest

from app.auth_restore_fence import fence_restored_auth
from app.models import EmailDeliveryJob, ProviderSpendBudget, User
from app.services import account_linking, email_auth, web_auth
from tests.postgresql_support import mvp_database


def test_restored_auth_fence_revokes_sessions_and_expires_proofs_and_outbox(mvp_database):
    async def run():
        email = f"restore-{uuid4().hex}@example.test"
        actor = uuid4().int >> 80
        async with mvp_database() as db:
            budget = await db.get(ProviderSpendBudget, 1)
            budget.blocked = False
            owner = User(telegram_id=actor)
            db.add(owner)
            await db.flush()
            cookie = await web_auth.rotate_session(db, owner.id, None, "telegram")
            login = await web_auth.issue(db, actor)
            link = await account_linking.start_telegram(db, actor)
            proof = await email_auth.start_registration(db, email, "Fixture", "synthetic-browser")
            await db.flush()
            now = await email_auth._now(db)
            mail = EmailDeliveryJob(
                id=uuid4(), proof_hash=web_auth._hash(proof.token), state="pending", ciphertext=b"synthetic",
                attempts=0, available_at=now, expires_at=now + email_auth.TTL,
            )
            db.add(mail)
            await db.flush()
            assert await web_auth.authenticate(db, cookie.secret) is not None
            counts = await fence_restored_auth(db)
            assert all(value >= 1 for value in counts.values())
            assert budget.blocked
            assert await web_auth.authenticate(db, cookie.secret) is None
            with pytest.raises(web_auth.InvalidLogin):
                await web_auth.challenge(db, login.secret)
            with pytest.raises(account_linking.InvalidLink):
                await account_linking._challenge(db, link.secret)
            with pytest.raises(email_auth.InvalidEmailProof):
                await email_auth._live_proof(db, proof.token, "verify")
            await db.refresh(mail)
            assert (mail.state, mail.ciphertext, mail.lease_until) == ("unknown", None, None)
            assert all(value == 0 for value in (await fence_restored_auth(db)).values())
            await db.rollback()

    asyncio.run(run())
