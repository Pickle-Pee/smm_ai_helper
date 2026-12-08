"""Fail-closed egress for dedicated W2 synthetic staging deployments."""
import hashlib
import json
import logging
from uuid import uuid4

import httpx
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.config import settings
from app.llm.provider_admission import has_workspace_admission

OFFICIAL_BASE = "https://api.openai.com/v1"
BUDGET_KEY = "brenvio:w2:provider-budget:v1"
MAX_WIRE_BYTES = 48_000
# With text-only inputs on the reviewed Responses endpoint, counting each UTF-8
# byte as a token overestimates text tokenization. Reserve extra framing tokens.
MAX_INPUT_TOKEN_ESTIMATE = 50_000
MAX_OUTPUT_TOKENS = 16_000
_TEXT_FIELDS = {"model", "input", "store", "reasoning", "max_output_tokens", "temperature", "text"}
_IMAGE_FIELDS = {"model", "prompt", "size", "quality", "response_format"}
log = logging.getLogger(__name__)

_RESERVE = """
if redis.call('HEXISTS', KEYS[1], 'blocked') == 1 or redis.call('HEXISTS', KEYS[1], 'in_flight') == 1 then return 0 end
local remaining = tonumber(redis.call('HGET', KEYS[1], ARGV[1]))
if not remaining or remaining <= 0 or remaining > tonumber(ARGV[2]) then return 0 end
redis.call('HINCRBY', KEYS[1], ARGV[1], -1)
redis.call('HSET', KEYS[1], 'in_flight', ARGV[3])
return 1
"""


class StagingProviderDenied(httpx.HTTPError):
    """The protected transport did not admit the request."""


def live_staging_enabled():
    return settings.WEB_WORKSPACE_LIVE_SYNTHETIC_STAGING


def payload_digest(payload):
    data = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def validate_staging_payload(url, payload, wire_size):
    """Validate the actual envelope. Only reviewed, exact fixture payloads may leave."""
    kind = {
        f"{OFFICIAL_BASE}/responses": "text",
        f"{OFFICIAL_BASE}/images/generations": "image",
    }.get(url)
    if (kind is None or settings.OPENAI_BASE_URL != OFFICIAL_BASE
            or not has_workspace_admission()
            or settings.WEB_WORKSPACE_SYNTHETIC_CONVERSATION_ENABLED
            or settings.TELEGRAM_BOT_TOKEN != "staging-disabled"
            or settings.OPENAI_API_KEY in {"", "w2-synthetic-offline"}
            or wire_size > MAX_WIRE_BYTES
            or wire_size + 1024 > MAX_INPUT_TOKEN_ESTIMATE):
        raise StagingProviderDenied("Staging provider admission denied")
    if kind == "text":
        messages = payload.get("input")
        if (payload.keys() - _TEXT_FIELDS or payload.get("store") is not False
                or type(payload.get("max_output_tokens")) is not int
                or not 1 <= payload["max_output_tokens"] <= MAX_OUTPUT_TOKENS
                or not isinstance(messages, list) or not 1 <= len(messages) <= 16
                or any(not isinstance(item, dict) or item.keys() != {"role", "content"}
                       or item["role"] not in {"system", "developer", "user", "assistant"}
                       or not isinstance(item["content"], str) for item in messages)):
            raise StagingProviderDenied("Staging provider payload rejected")
    elif payload.keys() - _IMAGE_FIELDS or not isinstance(payload.get("prompt"), str):
        raise StagingProviderDenied("Staging provider payload rejected")
    if (payload.get("model") not in settings.WEB_WORKSPACE_STAGING_MODELS
            or payload_digest(payload) not in settings.WEB_WORKSPACE_STAGING_PAYLOAD_SHA256):
        raise StagingProviderDenied("Staging fixture payload is unapproved")
    return kind


async def reserve_staging_post(url, payload, wire_size):
    kind = validate_staging_payload(url, payload, wire_size)
    # Reserve every network attempt before sending, conservatively including
    # failed connections. Never initialize or reset an allowance in application code.
    reservation = uuid4().hex
    try:
        async with Redis.from_url(settings.REDIS_URL, socket_connect_timeout=2, socket_timeout=2) as redis:
            admitted = await redis.eval(_RESERVE, 1, BUDGET_KEY, kind, 29 if kind == "text" else 1, reservation)
    except RedisError:
        raise StagingProviderDenied("Staging budget unavailable") from None
    if admitted != 1:
        raise StagingProviderDenied("Staging budget unavailable, exhausted or unresolved")
    return reservation


async def record_staging_response(response, reservation):
    if not region_rejected(response):
        try:
            async with Redis.from_url(settings.REDIS_URL, socket_connect_timeout=2, socket_timeout=2) as redis:
                await redis.eval("if redis.call('HGET', KEYS[1], 'in_flight') == ARGV[1] then "
                                 "return redis.call('HDEL', KEYS[1], 'in_flight') end return 0",
                                 1, BUDGET_KEY, reservation)
        except RedisError:
            raise StagingProviderDenied("Staging budget unavailable") from None
        return
    log.error("Staging provider region rejected")
    try:
        async with Redis.from_url(settings.REDIS_URL, socket_connect_timeout=2, socket_timeout=2) as redis:
            await redis.hset(BUDGET_KEY, "blocked", 1)
    except RedisError:
        raise StagingProviderDenied("Staging region rejected and budget store unavailable") from None
    raise StagingProviderDenied("Staging provider region rejected")


def region_rejected(response):
    if response.status_code != 403:
        return False
    try:
        body = response.json()
    except ValueError:
        return False
    error = body.get("error") if isinstance(body, dict) else None
    return isinstance(error, dict) and error.get("code") == "unsupported_country_region_territory"
