import asyncio
import os
import uuid
from datetime import timedelta

import pytest
from pydantic import SecretStr
from redis.asyncio import Redis
from redis.exceptions import ConnectionError
from sqlalchemy import delete, select

from app.config import settings
from app.models import EmailAuthProof, EmailDeliveryJob
from app.services import email_auth, email_delivery, email_outbox
from app.services.worker_drain_service import WorkerDrainControl
from app.workflows.queue import RedisWakeups
from tests.postgresql_support import mvp_database


@pytest.fixture
def outbox(mvp_database, monkeypatch):
    email = f"outbox-{uuid.uuid4().hex}@example.test"
    monkeypatch.setattr(settings, "WEB_EMAIL_OUTBOX_KEY", SecretStr("19" * 32))
    yield email, mvp_database, email_outbox.EmailWorker(mvp_database)

    async def cleanup():
        control = WorkerDrainControl(mvp_database)
        if (await control.status())["admission"] == "paused":
            await control.resume()
        async with mvp_database.begin() as db:
            await db.execute(delete(EmailAuthProof).where(EmailAuthProof.email == email))

    asyncio.run(cleanup())


async def enqueue(sessions, address, *, resend=False, browser="synthetic-bound-browser"):
    async with sessions.begin() as db:
        await email_auth._serialize_address(db, address)
        delivery = await email_auth.start_registration(db, address, "Fixture", browser)
        job_id = await email_outbox.enqueue(db, delivery, intentional_resend=resend)
        return job_id, delivery


@pytest.mark.parametrize("with_wakeup", [True, False])
def test_durable_enqueue_is_deduplicated_and_only_one_worker_sends(outbox, monkeypatch, with_wakeup):
    address, sessions, worker = outbox
    redis_url = os.getenv("REDIS_TEST_URL")
    if not redis_url:
        pytest.skip("REDIS_TEST_URL required")
    sent = []

    def send(delivery, *, before_data):
        assert before_data()
        sent.append(delivery)
        return email_delivery.Outcome.ACCEPTED

    monkeypatch.setattr(email_delivery, "send", send)

    async def scenario():
        # An application rollback leaves neither proof nor queue row.
        with pytest.raises(RuntimeError, match="rollback fixture"):
            async with sessions.begin() as db:
                delivery = await email_auth.start_registration(db, address, "Fixture", "rollback-browser")
                rolled_back_id = await email_outbox.enqueue(db, delivery)
                raise RuntimeError("rollback fixture")
        async with sessions() as db:
            assert await db.get(EmailDeliveryJob, rolled_back_id) is None

        one, two = await asyncio.gather(enqueue(sessions, address), enqueue(sessions, address))
        [(job_id, delivery)] = [result for result in (one, two) if result[0] is not None]
        async with sessions() as db:
            job = await db.get(EmailDeliveryJob, job_id)
            assert delivery.token.encode() not in job.ciphertext
            assert address.encode() not in job.ciphertext
            assert len((await db.scalars(select(EmailAuthProof).where(EmailAuthProof.email == address))).all()) == 1

        if with_wakeup:
            async with Redis.from_url(redis_url, decode_responses=True) as redis:
                queue = RedisWakeups(redis, key=f"test:auth-outbox:{job_id}")
                await queue.wake(str(job_id))
                await queue.wake(str(job_id))
                assert await queue.wait() == str(job_id)
                assert await queue.wait() == str(job_id)
            hints = (str(job_id), str(job_id))
        else:
            class UnavailableRedis:
                def pipeline(self, *, transaction):
                    raise ConnectionError("simulated wakeup outage")

            await RedisWakeups(UnavailableRedis(), key=f"test:auth-outbox:{job_id}").wake(str(job_id))
            hints = (None, None)
        fresh_worker = email_outbox.EmailWorker(sessions)
        results = await asyncio.gather(worker.once(hints[0]), fresh_worker.once(hints[1]))
        assert sorted(results) == [False, True]
        assert sent == [delivery]
        async with sessions() as db:
            job = await db.get(EmailDeliveryJob, job_id)
            assert (job.state, job.attempts, job.ciphertext) == ("accepted", 1, None)
        assert not await fresh_worker.once(str(job_id))

    asyncio.run(scenario())


def test_retry_schedule_and_restart_fences(outbox):
    address, sessions, worker = outbox

    async def scenario():
        job_id, _ = await enqueue(sessions, address)
        claim = await worker.claim(str(job_id))
        await worker.finish(claim, email_delivery.Outcome.TEMPORARY)
        assert not await worker.once(str(job_id))
        for expected_attempt, expected_delay in ((2, 10), (3, 20), (4, None)):
            async with sessions.begin() as db:
                job = await db.get(EmailDeliveryJob, job_id)
                now = await email_auth._now(db)
                assert job.available_at > now
                job.available_at = now
            fresh = email_outbox.EmailWorker(sessions)
            claim = await fresh.claim(str(job_id))
            assert claim.attempt == expected_attempt
            assert await fresh.begin_data(claim)
            await fresh.finish(claim, email_delivery.Outcome.TEMPORARY)
            async with sessions() as db:
                job = await db.get(EmailDeliveryJob, job_id)
                if expected_delay is None:
                    assert job.state == "exhausted" and job.ciphertext is None
                else:
                    delay = (job.available_at - await email_auth._now(db)).total_seconds()
                    assert expected_delay - 2 < delay <= expected_delay
        assert not await worker.once(str(job_id))

        replacement_id, _ = await enqueue(sessions, address, resend=True)
        abandoned = await worker.claim(str(replacement_id))
        async with sessions.begin() as db:
            job = await db.get(EmailDeliveryJob, replacement_id)
            job.lease_until = await email_auth._now(db) - timedelta(seconds=1)
        restarted = email_outbox.EmailWorker(sessions)
        replacement = await restarted.claim(str(replacement_id))
        assert replacement.attempt == abandoned.attempt + 1
        assert not await worker.begin_data(abandoned)
        assert await restarted.begin_data(replacement)

        control = WorkerDrainControl(sessions)
        paused = await control.pause()
        assert paused["lanes"]["email"]["outstanding_attempts"] == 1 and not paused["drained"]
        async with sessions.begin() as db:
            job = await db.get(EmailDeliveryJob, replacement_id)
            job.lease_until = await email_auth._now(db) - timedelta(seconds=1)
        assert await worker.claim(str(replacement_id)) is None
        assert (await control.status(require_drained=True))["drained"]
        await control.resume()
        assert not await restarted.once(str(replacement_id))
        async with sessions() as db:
            job = await db.get(EmailDeliveryJob, replacement_id)
            assert job.state == "unknown" and job.ciphertext is None

    asyncio.run(scenario())


def test_ttl_permanent_and_unknown_outcomes_are_terminal(outbox, monkeypatch):
    address, sessions, worker = outbox
    calls = []

    def send(delivery, *, before_data):
        calls.append(delivery)
        if len(calls) == 1:
            return email_delivery.Outcome.REJECTED
        assert before_data()
        return email_delivery.Outcome.UNKNOWN

    monkeypatch.setattr(email_delivery, "send", send)

    async def scenario():
        for expected in ("expired", "rejected", "unknown", "bad_ciphertext"):
            job_id, _ = await enqueue(sessions, address, resend=True)
            async with sessions.begin() as db:
                job = await db.get(EmailDeliveryJob, job_id)
                if expected == "expired":
                    job.expires_at = await email_auth._now(db) - timedelta(seconds=1)
                if expected == "bad_ciphertext":
                    job.ciphertext = job.ciphertext[:-1] + bytes([job.ciphertext[-1] ^ 1])
            assert await worker.once(str(job_id)) == (expected != "expired")
            assert not await worker.once(str(job_id))
            async with sessions() as db:
                job = await db.get(EmailDeliveryJob, job_id)
                assert job.state == ("rejected" if expected == "bad_ciphertext" else expected)
                assert job.ciphertext is None
        assert len(calls) == 2

    asyncio.run(scenario())
