import asyncio
import os
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from pydantic import SecretStr
from redis.asyncio import Redis
from starlette.requests import Request

from app.config import settings
from app.routers.web_email import throttle
from app.services import email_auth_rate as rate


@pytest.mark.parametrize("value, expected", [
    ("192.0.2.1", "192.0.2.1"),
    ("::ffff:192.0.2.1", "192.0.2.1"),
    ("2001:0db8:0:1::a", "2001:db8:0:1::/64"),
    ("not-an-address", "unknown"),
])
def test_source_normalization(value, expected):
    assert rate.network_source(value) == expected


def test_proxy_peers_and_secret_must_be_explicit(monkeypatch):
    monkeypatch.setattr(settings, "FORWARDED_ALLOW_IPS", "*")
    assert not rate.valid_proxy_peers()
    monkeypatch.setattr(settings, "FORWARDED_ALLOW_IPS", "192.0.2.1,2001:db8::1")
    assert rate.valid_proxy_peers()
    secret = SecretStr("fixture-rate-secret-" * 3)
    monkeypatch.setattr(settings, "WEB_CSRF_SECRET", secret)
    monkeypatch.setattr(settings, "WEB_AUTH_RATE_LIMIT_SECRET", secret)
    with pytest.raises(ValueError, match="not configured"):
        asyncio.run(rate.allow("fixture", "192.0.2.1"))


def test_throttle_uses_server_resolved_client(monkeypatch):
    allow = AsyncMock(return_value=True)
    monkeypatch.setattr(rate, "allow", allow)
    request = Request({
        "type": "http", "client": ("192.0.2.1", 5000),
        "headers": [(b"x-forwarded-for", b"198.51.100.8"), (b"x-brenvio-client", b"198.51.100.9")],
    })
    assert asyncio.run(throttle(request, "fixture", "subject")) is None
    allow.assert_awaited_once_with("fixture", "192.0.2.1", "subject")


def test_atomic_limits_do_not_share_a_global_authentication_bucket(monkeypatch):
    url = os.getenv("REDIS_TEST_URL")
    if not url:
        pytest.skip("REDIS_TEST_URL is required for the Redis admission test")
    operation = f"fixture-{uuid4().hex}"
    monkeypatch.setattr(settings, "WEB_AUTH_RATE_LIMIT_SECRET", SecretStr(uuid4().hex))
    monkeypatch.setattr(settings, "REDIS_URL", url)
    monkeypatch.setattr(rate, "SOURCE_LIMIT", 4)
    monkeypatch.setattr(rate, "SUBJECT_LIMIT", 2)

    async def run():
        async with Redis.from_url(url) as redis:
            pattern = f"brenvio:email-auth:v2:{operation}:*"
            try:
                # Equivalent source representations share an IP quota.
                attempts = await asyncio.gather(*(
                    rate.allow(operation, source, f"subject-{index}")
                    for index, source in enumerate(["192.0.2.1", "::ffff:192.0.2.1"] * 4)
                ))
                assert sum(attempts) == 4
                assert await rate.allow(operation, "192.0.2.2", "other-account")
                same_subject = await asyncio.gather(*(
                    rate.allow(operation, f"192.0.2.{index}", "shared-subject")
                    for index in range(3, 10)
                ))
                assert sum(same_subject) == 2
                keys = [key async for key in redis.scan_iter(match=pattern)]
                assert keys and all(b"192.0.2." not in key and b"shared-subject" not in key for key in keys)
                assert all(0 < ttl <= rate.WINDOW for ttl in await asyncio.gather(*(redis.ttl(key) for key in keys)))
            finally:
                keys = [key async for key in redis.scan_iter(match=pattern)]
                if keys:
                    await redis.delete(*keys)

    asyncio.run(run())

def test_history_pages_do_not_share_auth_limits(monkeypatch):
    url = os.getenv("REDIS_TEST_URL")
    if not url:
        pytest.skip("REDIS_TEST_URL is required for the Redis admission test")
    monkeypatch.setattr(settings, "WEB_AUTH_RATE_LIMIT_SECRET", SecretStr(uuid4().hex))
    monkeypatch.setattr(settings, "REDIS_URL", url)
    actor = uuid4().int >> 80

    async def consume(operation, count):
        return [await rate.allow(operation, actor, str(actor), telegram_actor=True) for _ in range(count)]

    async def exercise():
        assert await consume("account-link-bot", 6) == [True] * 5 + [False]
        assert await consume("linked-web-threads-read_shared_messages", 10) == [True] * 10
        assert await consume("linked-web-threads-read_saved_result", 121) == [True] * 120 + [False]
        assert await consume("account-link-bot", 1) == [False]

    asyncio.run(exercise())
