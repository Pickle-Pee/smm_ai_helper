"""Fail-closed, atomic Redis accounting for public email proof operations."""
import hmac
import ipaddress

from redis.asyncio import Redis

from app.config import settings
from app.redis_keys import EMAIL_AUTH_PREFIX

WINDOW = 300
SOURCE_LIMIT = 30
SUBJECT_LIMIT = 5
# Internal, authenticated Telegram navigation only. Never share these buckets
# with linking, authentication, code challenges or requests that can generate.
_HISTORY_READS = {"linked-web-threads-read_saved_result", "linked-web-threads-read_shared_messages"}
HISTORY_PAGE_LIMIT = 120
_CONSUME = """
for i, key in ipairs(KEYS) do
    if tonumber(redis.call('GET', key) or '0') >= tonumber(ARGV[i + 1]) then return 0 end
end
for _, key in ipairs(KEYS) do
    if redis.call('INCR', key) == 1 then redis.call('EXPIRE', key, tonumber(ARGV[1])) end
end
return 1
"""


def configured():
    key = settings.WEB_AUTH_RATE_LIMIT_SECRET.get_secret_value()
    return len(key.encode()) >= 32 and key not in {
        settings.WEB_CSRF_SECRET.get_secret_value(), settings.BOT_BACKEND_TOKEN,
        settings.RELEASE_BARRIER_TOKEN.get_secret_value(), settings.WEB_EMAIL_OUTBOX_KEY.get_secret_value(),
    }


def valid_proxy_peers():
    peers = settings.FORWARDED_ALLOW_IPS
    try:
        if peers:
            for peer in peers.split(","):
                ipaddress.ip_address(peer.strip())
    except ValueError:
        return False
    return True


def network_source(host: str) -> str:
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return "unknown"
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return str(address.ipv4_mapped)
        return str(ipaddress.IPv6Network((address, 64), strict=False))
    return str(address)


async def allow(operation, source, subject=None, *, telegram_actor=False):
    if not configured():
        raise ValueError("Auth rate limiting is not configured")
    secret = settings.WEB_AUTH_RATE_LIMIT_SECRET.get_secret_value().encode()
    prefix = f"{EMAIL_AUTH_PREFIX}{operation}:"

    def digest(value):
        return hmac.digest(secret, (prefix + value).encode(), "sha256").hex()

    source_key = "actor:" + str(source) if telegram_actor else "ip:" + network_source(source)
    keys = [prefix + digest(source_key)]
    navigation = telegram_actor and operation in _HISTORY_READS
    limits = [HISTORY_PAGE_LIMIT if navigation else SOURCE_LIMIT]
    if subject is not None:
        keys.append(prefix + digest("subject:" + subject))
        limits.append(HISTORY_PAGE_LIMIT if navigation else SUBJECT_LIMIT)
    async with Redis.from_url(settings.REDIS_URL, socket_connect_timeout=2, socket_timeout=2) as redis:
        return bool(await redis.eval(_CONSUME, len(keys), *keys, WINDOW, *limits))
