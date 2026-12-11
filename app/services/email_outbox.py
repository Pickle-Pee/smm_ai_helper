"""PostgreSQL authentication outbox. Redis carries only disposable wakeups."""

import logging
import re
import uuid
from dataclasses import dataclass, field
from datetime import timedelta
from functools import partial
from secrets import token_bytes

import anyio
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import and_, or_, select, update

from app.config import settings
from app.models import EmailAuthProof, EmailDeliveryJob
from app.redis_keys import EMAIL_WAKEUP_KEY as QUEUE_KEY
from app.services import email_auth, email_delivery, web_auth
from app.services.worker_drain_service import claim_admitted
from app.workflows.queue import RedisWakeups

log = logging.getLogger(__name__)
MAX_ATTEMPTS = 4
LEASE = timedelta(seconds=90)
DELIVERY_TTL = timedelta(minutes=5)
DUPLICATE_WINDOW = timedelta(seconds=30)


def _cipher() -> AESGCM:
    key = settings.WEB_EMAIL_OUTBOX_KEY.get_secret_value()
    if not re.fullmatch(r"[a-fA-F0-9]{64}", key):
        raise ValueError("invalid email outbox key")
    return AESGCM(bytes.fromhex(key))


def configured() -> bool:
    try:
        _cipher()
    except ValueError:
        return False
    return email_delivery.configured()


def _aad(job_id, proof, email, kind):
    return f"brenvio:email-outbox:v1:{job_id}:{proof}:{email}:{kind}".encode("ascii")


async def enqueue(db, delivery, *, intentional_resend=False) -> uuid.UUID | None:
    proof_hash = web_auth._hash(delivery.token)
    await db.flush()
    proof = await db.get(EmailAuthProof, proof_hash)
    if not intentional_resend:
        # The request holds the address or attachment session lock. A different
        # browser, attachment session or credential generation needs its own proof.
        duplicate = await db.scalar(select(EmailDeliveryJob.id).join(EmailAuthProof).where(
            EmailAuthProof.email == proof.email, EmailAuthProof.kind == proof.kind,
            EmailAuthProof.browser_hash.is_not_distinct_from(proof.browser_hash),
            EmailAuthProof.display_name.is_not_distinct_from(proof.display_name),
            EmailAuthProof.credential_at.is_not_distinct_from(proof.credential_at),
            EmailAuthProof.telegram_session_id.is_not_distinct_from(proof.telegram_session_id),
            EmailAuthProof.consumed_at.is_(None),
            EmailAuthProof.created_at > proof.created_at - DUPLICATE_WINDOW,
            EmailDeliveryJob.state.in_(("pending", "preparing", "sending", "accepted", "unknown")
                                      if delivery.deliverable else ("suppressed",)),
        ).limit(1))
        if duplicate is not None:
            await db.delete(proof)
            return None
    job_id = uuid.uuid4()
    nonce = token_bytes(12)
    ciphertext = nonce + _cipher().encrypt(
        nonce, delivery.token.encode("ascii"), _aad(job_id, proof_hash, proof.email, proof.kind),
    )
    db.add(EmailDeliveryJob(
        id=job_id, proof_hash=proof_hash, attempts=0,
        state="pending" if delivery.deliverable else "suppressed",
        ciphertext=ciphertext if delivery.deliverable else None,
        available_at=proof.created_at, expires_at=min(proof.expires_at, proof.created_at + DELIVERY_TTL),
    ))
    return job_id if delivery.deliverable else None


async def wake(job_id):
    queue = RedisWakeups(key=QUEUE_KEY)
    try:
        await queue.wake(str(job_id))
    finally:
        await queue.close()


@dataclass(frozen=True)
class Claim:
    id: uuid.UUID
    attempt: int
    proof_hash: str = field(repr=False)
    email: str = field(repr=False)
    kind: str
    ciphertext: bytes = field(repr=False)


def _finish(job, state, failure=None):
    job.state = state
    job.failure = failure
    job.ciphertext = None
    job.lease_until = None


class EmailWorker:
    def __init__(self, sessions):
        self.sessions = sessions

    async def claim(self, job_id=None):
        async with self.sessions.begin() as db:
            admitted = await claim_admitted(db)
            now = await email_auth._now(db)
            job = EmailDeliveryJob
            # Never reclaim a send after its DATA fence, even after restart.
            await db.execute(update(job).where(job.state == "sending", job.lease_until <= now).values(
                state="unknown", failure="data_fence_expired", ciphertext=None, lease_until=None,
            ))
            await db.execute(update(job).where(
                job.state.in_(("pending", "preparing")), job.expires_at <= now,
            ).values(state="expired", failure=None, ciphertext=None, lease_until=None))
            await db.execute(update(job).where(
                job.state == "preparing", job.lease_until <= now, job.attempts >= MAX_ATTEMPTS,
            ).values(state="exhausted", failure="preparation_attempts", ciphertext=None, lease_until=None))
            if not admitted:
                return None
            query = select(job, EmailAuthProof).join(EmailAuthProof).where(
                or_(and_(job.state == "pending", job.available_at <= now),
                    and_(job.state == "preparing", job.lease_until <= now)),
            )
            if job_id is not None:
                try:
                    query = query.where(job.id == uuid.UUID(job_id))
                except ValueError:
                    return None
            row = (await db.execute(query.order_by(job.available_at, job.id).limit(1)
                                    .with_for_update(skip_locked=True, of=job))).first()
            if row is None:
                return None
            delivery, proof = row
            if proof.consumed_at is not None or proof.expires_at <= now:
                _finish(delivery, "expired")
                return None
            delivery.state = "preparing"
            delivery.attempts += 1
            delivery.lease_until = now + LEASE
            return Claim(delivery.id, delivery.attempts, delivery.proof_hash, proof.email, proof.kind,
                         delivery.ciphertext)

    async def begin_data(self, claim):
        async with self.sessions.begin() as db:
            job = await db.get(EmailDeliveryJob, claim.id, with_for_update=True)
            if job is None or job.attempts != claim.attempt or job.state != "preparing":
                return False
            now = await email_auth._now(db)
            proof = await db.get(EmailAuthProof, job.proof_hash)
            if (job.expires_at <= now or proof is None or proof.consumed_at is not None
                    or proof.expires_at <= now):
                _finish(job, "expired")
                return False
            if job.lease_until <= now:
                return False
            job.state = "sending"
            job.lease_until = now + LEASE
            return True

    async def finish(self, claim, outcome, *, failure=None):
        async with self.sessions.begin() as db:
            job = await db.get(EmailDeliveryJob, claim.id, with_for_update=True)
            if job is None or job.attempts != claim.attempt or job.state not in ("preparing", "sending"):
                return
            if outcome == email_delivery.Outcome.TEMPORARY:
                now = await email_auth._now(db)
                due = now + timedelta(seconds=5 * 2 ** (claim.attempt - 1))
                if claim.attempt < MAX_ATTEMPTS and due < job.expires_at:
                    job.state = "pending"
                    job.available_at = due
                    job.lease_until = None
                    job.failure = "temporary_smtp"
                    return
                _finish(job, "exhausted", "temporary_smtp")
            else:
                _finish(job, outcome.value, failure)
        if outcome != email_delivery.Outcome.ACCEPTED:
            log.warning("web_email_delivery_terminal state=%s", outcome.value)

    async def once(self, job_id=None):
        claim = await self.claim(job_id)
        if claim is None:
            return False
        try:
            token = _cipher().decrypt(
                claim.ciphertext[:12], claim.ciphertext[12:],
                _aad(claim.id, claim.proof_hash, claim.email, claim.kind),
            ).decode("ascii")
        except (InvalidTag, ValueError):
            await self.finish(claim, email_delivery.Outcome.REJECTED, failure="invalid_ciphertext")
            return True
        send = partial(
            email_delivery.send, email_auth.EmailDelivery(claim.email, token, claim.kind),
            before_data=partial(anyio.from_thread.run, self.begin_data, claim),
        )
        outcome = await anyio.to_thread.run_sync(send)
        if outcome is not None:
            await self.finish(claim, outcome)
        return True
