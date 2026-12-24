"""Fail-closed egress for dedicated W2 synthetic staging deployments."""
import asyncio
import hashlib
import json
import logging
import re
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

from app.llm import spend_journal
from app.llm.provider_retry import ambiguous_response
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.config import settings
from app.llm.provider_admission import (
    check_provider_admission, derived_parent, has_native_admission, has_synthetic_workspace_admission, has_workspace_admission,
)
from app.model_generation_policy import ModuleOutputBudget
from app.redis_keys import STAGING_BUDGET_KEY as BUDGET_KEY

OFFICIAL_BASE = "https://api.openai.com/v1"
MAX_WIRE_BYTES = 48_000
# With text-only inputs on the reviewed Responses endpoint, counting each UTF-8
# byte as a token overestimates text tokenization. Reserve extra framing tokens.
MAX_INPUT_TOKEN_ESTIMATE = 50_000
# Compiled modules carry the complete Expert Core and a strict response schema.
# Keep the ordinary request bounds and use a separate reviewed price for this envelope.
MAX_COMPILED_WIRE_BYTES = 160_000
MAX_COMPILED_INPUT_TOKEN_ESTIMATE = 162_000
MAX_VIRTUAL_CMO_WIRE_BYTES = 200_000
MAX_VIRTUAL_CMO_INPUT_TOKEN_ESTIMATE = 202_000
# GPT-6 Luna Standard, 202k default-cache writes and 16k output plus 10% regional premium.
MIN_VIRTUAL_CMO_EXPANDED_MICROUSD = 38_000
MAX_OUTPUT_TOKENS = 16_000
# Additional per-POST ceilings for the isolated Wave 12 plan, not price estimates.
_OPERATION_UNIT_CAP = {"text": 250_000, "image": 1_000_000}
_TEXT_FIELDS = {"model", "input", "store", "reasoning", "max_output_tokens", "temperature", "text", "service_tier"}
_IMAGE_FIELDS = {"model", "prompt", "size", "quality", "response_format"}
log = logging.getLogger(__name__)

_RESERVE = """
if redis.call('HEXISTS', KEYS[1], 'blocked') == 1 or redis.call('HEXISTS', KEYS[1], 'in_flight') == 1 then return 0 end
local mode = redis.call('HGET', KEYS[1], 'operations')
if (mode and mode ~= '1') or (mode == '1') ~= (ARGV[7] ~= '') then return 0 end
local fields = {'text', 'image', 'microusd'}
local prefixes = {''}
if mode then table.insert(prefixes, ARGV[7]) end
for index, prefix in ipairs(prefixes) do
    for i, field in ipairs(fields) do
        local value = redis.call('HGET', KEYS[1], prefix .. field)
        local limit = tonumber(ARGV[i + (index - 1) * 7])
        if not value or not string.match(value, '^%d+$') or
           (#value > 1 and string.sub(value, 1, 1) == '0') or
           tonumber(value) > limit then return 0 end
        if field == ARGV[4] and tonumber(value) <= 0 then return -1 end
        if field == 'microusd' and tonumber(value) < tonumber(ARGV[5]) then return -1 end
    end
end
for _, prefix in ipairs(prefixes) do
    redis.call('HINCRBY', KEYS[1], prefix .. ARGV[4], -1)
    redis.call('HINCRBY', KEYS[1], prefix .. 'microusd', -tonumber(ARGV[5]))
end
redis.call('HSET', KEYS[1], 'in_flight', ARGV[6])
return 1
"""


class StagingProviderDenied(httpx.HTTPError):
    """The protected transport did not admit the request."""


class StagingBudgetExhausted(StagingProviderDenied):
    """Redis confirmed insufficient allowance before any send for this attempt."""


def live_staging_enabled():
    return settings.WEB_WORKSPACE_LIVE_SYNTHETIC_STAGING


def payload_digest(payload):
    data = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def budget_limits():
    limits = {"text": settings.WEB_WORKSPACE_STAGING_TEXT_POST_LIMIT,
              "image": settings.WEB_WORKSPACE_STAGING_IMAGE_POST_LIMIT,
              "microusd": settings.WEB_WORKSPACE_STAGING_SPEND_LIMIT_MICROUSD}
    if any(value is None for value in limits.values()):
        raise StagingProviderDenied("Staging budget limits are missing")
    return limits


def dedicated_runtime():
    return (live_staging_enabled()
            and urlsplit(settings.DATABASE_URL).path == "/brenvio_w2_staging"
            and not settings.WEB_WORKSPACE_SYNTHETIC_CONVERSATION_ENABLED
            and settings.TELEGRAM_BOT_TOKEN == "staging-disabled"
            and settings.OPENAI_BASE_URL == OFFICIAL_BASE
            and settings.OPENAI_API_KEY not in {"", "w2-synthetic-offline"})


# Reject recognizable credential material even in provider-derived text.
_CREDENTIAL = re.compile(
    r"\b(?:sk-[a-z0-9_-]{12,}|[0-9]{6,}:[a-z0-9_-]{20,}|Bearer\s+[a-z0-9._~+/-]{16,})\b"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----",
    re.IGNORECASE,
)


def native_template(stage, payload):
    """Pin all but one server-produced value. Domain-separated from exact wires."""
    if stage == "image":
        field = payload["prompt"]
        frozen = dict(payload, prompt=None)
    elif stage == "answer":
        system, user = payload["input"]
        prefix = "INPUT_JSON:\n"
        if user["role"] != "user" or not user["content"].startswith(prefix):
            raise ValueError
        data = json.loads(user["content"][len(prefix):])
        field = data.pop("facts_json")
        if not isinstance(field, dict):
            raise ValueError
        frozen = dict(payload, input=[system, dict(user, content=data)])
    else:
        raise ValueError
    return payload_digest(["native.continuation.v1", stage, frozen]), field


def _continuation(stage, payload):
    if not has_native_admission() or stage not in ("answer", "image"):
        return None
    try:
        template, field = native_template(stage, payload)
        parent = derived_parent("brief" if stage == "image" else "facts", field)
    except (KeyError, TypeError, ValueError, AttributeError):
        return None
    if parent and template in settings.WEB_WORKSPACE_STAGING_PAYLOAD_SHA256:
        return template, parent


def validate_staging_payload(url, payload, wire_size, *, output_budget: ModuleOutputBudget | None = None,
                             stage=None):
    """Validate the actual endpoint envelope and its server-owned source admission."""
    kind = {
        f"{OFFICIAL_BASE}/responses": "text",
        f"{OFFICIAL_BASE}/images/generations": "image",
    }.get(url)
    if (kind is None or not dedicated_runtime() or not (has_workspace_admission() or has_native_admission())
            or not isinstance(payload, dict)):
        raise StagingProviderDenied("Staging provider admission denied")
    wire_limit = MAX_WIRE_BYTES
    input_limit = MAX_INPUT_TOKEN_ESTIMATE
    if kind == "text":
        messages = payload.get("input")
        if (payload.keys() - _TEXT_FIELDS or payload.get("store") is not False
                or type(payload.get("max_output_tokens")) is not int
                or not 1 <= payload["max_output_tokens"] <= MAX_OUTPUT_TOKENS
                or not isinstance(messages, list) or not 1 <= len(messages) <= 16
                or any(not isinstance(item, dict) or item.keys() != {"role", "content"}
                       or item["role"] not in ("system", "developer", "user", "assistant")
                       or not isinstance(item["content"], str) for item in messages)):
            raise StagingProviderDenied("Staging provider payload rejected")
        if ("temperature" in payload and (type(payload["temperature"]) not in {int, float}
                                          or not 0 <= payload["temperature"] <= 2)):
            raise StagingProviderDenied("Staging text settings rejected")
        compiled_module = False
        if "text" in payload:
            text = payload["text"]
            fmt = text.get("format") if isinstance(text, dict) and text.keys() == {"format"} else None
            schema_format = (isinstance(fmt, dict) and fmt.keys() == {"type", "name", "schema", "strict"}
                             and fmt["type"] == "json_schema" and isinstance(fmt["name"], str)
                             and bool(fmt["name"]) and isinstance(fmt["schema"], dict)
                             and type(fmt["strict"]) is bool)
            if fmt != {"type": "json_object"} and not schema_format:
                raise StagingProviderDenied("Staging text format rejected")
            scoped_module = (schema_format and fmt["name"] == "module_output" and fmt["strict"]
                             and payload.get("model") == settings.DEFAULT_TEXT_MODEL_HARD
                             and has_synthetic_workspace_admission() and messages[0]["role"] == "system")
            compiled_module = scoped_module and messages[0]["content"].startswith("<!-- EXPERT_CORE:")
            if scoped_module and (compiled_module or output_budget is ModuleOutputBudget.POSITIONING_VERIFICATION):
                wire_limit = MAX_COMPILED_WIRE_BYTES
                input_limit = MAX_COMPILED_INPUT_TOKEN_ESTIMATE
        if "service_tier" in payload:
            if not (compiled_module and output_budget is ModuleOutputBudget.VIRTUAL_CMO
                    and payload.get("model") == "gpt-6-luna" and payload["service_tier"] == "default"):
                raise StagingProviderDenied("Staging service tier rejected")
            reserved = settings.WEB_WORKSPACE_STAGING_MAX_POST_MICROUSD.get("gpt-6-luna", 0)
            if reserved >= MIN_VIRTUAL_CMO_EXPANDED_MICROUSD:
                wire_limit = MAX_VIRTUAL_CMO_WIRE_BYTES
                input_limit = MAX_VIRTUAL_CMO_INPUT_TOKEN_ESTIMATE
        if "reasoning" in payload and payload["reasoning"] != {"effort": "low"}:
            if not (compiled_module and output_budget is ModuleOutputBudget.MARKET_ANALYSIS
                    and payload.get("model") == "gpt-6-luna"
                    and settings.GPT6_LUNA_MARKET_REASONING_EFFORT == "medium"
                    and payload["reasoning"] == {"effort": "medium"}):
                raise StagingProviderDenied("Staging text settings rejected")
    elif (payload.keys() - _IMAGE_FIELDS or not isinstance(payload.get("prompt"), str)
          or not payload["prompt"] or payload.get("size") not in (
              "auto", "256x256", "512x512", "1024x1024", "1024x1536", "1536x1024", "1024x1792", "1792x1024",
          ) or payload.get("quality") not in ("auto", "low", "medium", "high", "standard", "hd")
          or payload.get("response_format", "b64_json") != "b64_json"):
        raise StagingProviderDenied("Staging image settings rejected")
    if not 0 < wire_size <= wire_limit or wire_size + 1024 > input_limit:
        raise StagingProviderDenied("Staging provider envelope exceeds its byte limit")
    model = payload.get("model")
    if not isinstance(model, str) or model not in settings.WEB_WORKSPACE_STAGING_MODELS:
        raise StagingProviderDenied("Staging provider model is unapproved")
    if _CREDENTIAL.search(json.dumps(payload, ensure_ascii=False)):
        raise StagingProviderDenied("Staging payload contains credential markers")
    if (not has_synthetic_workspace_admission()
            and payload_digest(payload) not in settings.WEB_WORKSPACE_STAGING_PAYLOAD_SHA256
            and not _continuation(stage, payload)):
        raise StagingProviderDenied("Staging fixture payload is unapproved")
    return kind


async def reserve_staging_post(url, payload, wire_size, *, output_budget: ModuleOutputBudget | None = None,
                               call_id=None, stage=None):
    kind = validate_staging_payload(url, payload, wire_size, output_budget=output_budget, stage=stage)
    continuation = _continuation(stage, payload)
    digest = await check_provider_admission()
    operations = settings.WEB_WORKSPACE_STAGING_OPERATION_LIMITS
    # Dynamic workspace calls are authorized by source, not a fixed wire
    # fixture. Missing operation configuration must never select legacy mode.
    if operations is None and (has_synthetic_workspace_admission() or digest is not None):
        raise StagingProviderDenied("Staging operation limits are required")
    prefix, row = "", ()
    if operations is not None:
        if (not (has_synthetic_workspace_admission() or has_native_admission())
                or digest not in settings.WEB_WORKSPACE_STAGING_INPUT_SHA256
                or digest not in operations):
            raise StagingProviderDenied("Staging operation is unapproved")
        prefix, row = digest + ":", operations[digest]
    limits = budget_limits()
    charge = settings.WEB_WORKSPACE_STAGING_MAX_POST_MICROUSD.get(payload["model"])
    if (charge is None or charge > limits["microusd"]
            or (operations is not None and charge > _OPERATION_UNIT_CAP[kind])):
        raise StagingProviderDenied("Staging model has no reviewed cost ceiling")
    # Reserve every network attempt before sending, conservatively including
    # failed connections. Never initialize or reset an allowance in application code.
    reservation = uuid4().hex
    try:
        async with Redis.from_url(settings.REDIS_URL, socket_connect_timeout=2, socket_timeout=2) as redis:
            admitted = await redis.eval(_RESERVE, 1, BUDGET_KEY, limits["text"], limits["image"],
                                        limits["microusd"], kind, charge, reservation, prefix, *row)
    except RedisError:
        raise StagingProviderDenied("Staging budget unavailable") from None
    if admitted == -1:
        raise StagingBudgetExhausted("Staging budget exhausted")
    if admitted != 1:
        raise StagingProviderDenied("Staging budget unavailable, exhausted or unresolved")
    try:
        # The final gate is still inside the reservation owner, before the
        # transport receives authority to send. No refund on network errors.
        confirmed = await check_provider_admission()
        if prefix and confirmed != digest:
            raise StagingProviderDenied("Staging operation changed")
        if call_id is None:
            return reservation  # Redis-only budget probe. No transport authority.
        ticket = await spend_journal.begin(call_id, kind, payload, stage, charge, source=digest,
                                           token=reservation, input_limit=wire_size + 1024, continuation=continuation)
        return reservation, ticket
    except BaseException:
        await asyncio.shield(_release_before_send(reservation, kind, charge, limits, prefix, row))
        raise


async def _release_before_send(reservation, kind, charge, limits, prefix, row):
    script = """
    if redis.call('HGET', KEYS[1], 'in_flight') ~= ARGV[1] then return 0 end
    local prefixes = {''}
    if ARGV[6] ~= '' then table.insert(prefixes, ARGV[6]) end
    for index, prefix in ipairs(prefixes) do
        local slots = redis.call('HGET', KEYS[1], prefix .. ARGV[2])
        local money = redis.call('HGET', KEYS[1], prefix .. 'microusd')
        local pos = (index - 1) * 3
        if not slots or not money or not string.match(slots, '^%d+$') or not string.match(money, '^%d+$')
           or tonumber(slots) >= tonumber(ARGV[4+pos])
           or tonumber(money) + tonumber(ARGV[3]) > tonumber(ARGV[5+pos]) then return 0 end
    end
    for _, prefix in ipairs(prefixes) do
        redis.call('HINCRBY', KEYS[1], prefix .. ARGV[2], 1)
        redis.call('HINCRBY', KEYS[1], prefix .. 'microusd', ARGV[3])
    end
    return redis.call('HDEL', KEYS[1], 'in_flight')
    """
    try:
        async with Redis.from_url(settings.REDIS_URL, socket_connect_timeout=2, socket_timeout=2) as redis:
            extra = (row[0 if kind == "text" else 1], row[2]) if row else ()
            if await redis.eval(script, 1, BUDGET_KEY, reservation, kind, charge,
                                limits[kind], limits["microusd"], prefix, *extra):
                return
    except RedisError:
        pass
    log.error("Staging pre-dispatch release unconfirmed reservation=%s", reservation)


def log_staging_post(request, reservation):
    log.info("Staging POST dispatch reservation=%s endpoint=%s wire_sha256=%s",
             reservation, request.url.path, hashlib.sha256(request.content).hexdigest())


async def record_staging_response(response, reservation):
    if ambiguous_response(response):
        # The provider may already have accepted the request. Reconciliation
        # owns the outstanding reservation, even across a process restart.
        log.error("Staging response unresolved reservation=%s", reservation)
        return
    if not region_rejected(response):
        try:
            async with Redis.from_url(settings.REDIS_URL, socket_connect_timeout=2, socket_timeout=2) as redis:
                cleared = await redis.eval("if redis.call('HGET', KEYS[1], 'in_flight') == ARGV[1] then "
                                 "return redis.call('HDEL', KEYS[1], 'in_flight') end return 0",
                                     1, BUDGET_KEY, reservation)
                if cleared != 1:
                    log.error("Staging receipt token mismatch reservation=%s", reservation)
        except RedisError:
            # Never discard the observed HTTP response. The unresolved token
            # still fences the next POST and no allowance has been restored.
            log.error("Staging receipt write unconfirmed reservation=%s", reservation)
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
