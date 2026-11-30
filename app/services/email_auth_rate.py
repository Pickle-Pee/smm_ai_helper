"""Fail-closed, atomic Redis accounting for public email proof operations."""
import hmac

from redis.asyncio import Redis

from app.config import settings

WINDOW = 300
_CONSUME = """
for i, key in ipairs(KEYS) do
    if tonumber(redis.call('GET', key) or '0') >= tonumber(ARGV[i + 1]) then return 0 end
end
for _, key in ipairs(KEYS) do
    if redis.call('INCR', key) == 1 then redis.call('EXPIRE', key, tonumber(ARGV[1])) end
end
return 1
"""


async def allow(operation, ip, subject=None):
    secret = settings.WEB_CSRF_SECRET.get_secret_value().encode()
    prefix = f"brenvio:email-auth:v1:{operation}:"

    def digest(value):
        return hmac.digest(secret, (prefix + value).encode(), "sha256").hex()

    keys = [prefix + "all", prefix + digest("ip:" + ip)]
    limits = [300, 30]
    if subject is not None:
        keys.append(prefix + digest("subject:" + subject))
        limits.append(5)
    async with Redis.from_url(settings.REDIS_URL, socket_connect_timeout=2, socket_timeout=2) as redis:
        return bool(await redis.eval(_CONSUME, len(keys), *keys, WINDOW, *limits))
