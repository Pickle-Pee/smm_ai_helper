"""Check the dedicated staging runtime. The only provider request is GET /v1/models."""
import asyncio
import json
import os
import socket

import httpx
from redis.asyncio import Redis

from app.config import settings
from app.llm.staging_policy import BUDGET_KEY, OFFICIAL_BASE, region_rejected


async def run():
    if (not settings.WEB_WORKSPACE_LIVE_SYNTHETIC_STAGING
            or settings.WEB_WORKSPACE_SYNTHETIC_CONVERSATION_ENABLED
            or settings.TELEGRAM_BOT_TOKEN != "staging-disabled"
            or settings.OPENAI_BASE_URL != OFFICIAL_BASE
            or settings.OPENAI_API_KEY in {"", "w2-synthetic-offline"}
            or not settings.WEB_WORKSPACE_STAGING_MODELS):
        raise SystemExit("BLOCKED: Staging provider configuration is incomplete")
    async with Redis.from_url(settings.REDIS_URL, decode_responses=True,
                             socket_connect_timeout=2, socket_timeout=2) as redis:
        budget = await redis.hgetall(BUDGET_KEY)
        if ("blocked" in budget or "in_flight" in budget
                or any(not budget.get(key, "").isdecimal() or int(budget[key]) > limit
                       for key, limit in (("text", 29), ("image", 1)))):
            raise SystemExit("BLOCKED: Reconcile the staging budget ledger before preflight")
        addresses = await asyncio.to_thread(socket.getaddrinfo, "api.openai.com", 443)
        async with httpx.AsyncClient(trust_env=False, timeout=10) as client:
            response = await client.get(f"{OFFICIAL_BASE}/models",
                                        headers={"Authorization": f"Bearer {settings.OPENAI_API_KEY}"})
        if region_rejected(response):
            await redis.hset(BUDGET_KEY, "blocked", 1)
            raise SystemExit("BLOCKED: unsupported_country_region_territory")
        if response.status_code != 200:
            raise SystemExit(f"BLOCKED: models HTTP {response.status_code}")
        models = {model["id"] for model in response.json()["data"]}
        configured = settings.WEB_WORKSPACE_STAGING_MODELS
        if not configured <= models:
            raise SystemExit("BLOCKED: a configured model is unavailable to the staging credential")
        print(json.dumps({"network_namespace": os.readlink("/proc/self/ns/net"),
                          "dns_records": len(addresses), "tls_verified": True,
                          "models": sorted(configured), "status": response.status_code,
                          "remaining_text": int(budget["text"]), "remaining_image": int(budget["image"])}))


if __name__ == "__main__":
    try:
        asyncio.run(run())
    except (OSError, ValueError, LookupError, TypeError, httpx.HTTPError):
        raise SystemExit("BLOCKED: Staging network or model response check failed") from None
