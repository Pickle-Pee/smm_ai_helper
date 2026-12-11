"""Check the dedicated staging runtime. The only provider request is GET /v1/models."""
import asyncio
import json
import os
from pathlib import Path
import socket

import httpx
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.config import settings
from app.llm.staging_policy import BUDGET_KEY, OFFICIAL_BASE, budget_limits, dedicated_runtime, region_rejected


async def run():
    if (not dedicated_runtime() or not settings.WEB_WORKSPACE_STAGING_MODELS
            or not settings.WEB_WORKSPACE_STAGING_INPUT_SHA256):
        raise SystemExit("BLOCKED: Staging provider configuration is incomplete")
    if os.getenv("SSL_CERT_FILE") or not Path(settings.WEB_EMAIL_SMTP_CA_FILE or "/missing").is_file():
        raise SystemExit("BLOCKED: Mailpit requires its own CA setting")
    limits = budget_limits()
    configured = settings.WEB_WORKSPACE_STAGING_MODELS
    rates = settings.WEB_WORKSPACE_STAGING_MAX_POST_MICROUSD
    if not configured <= rates.keys() or any(rates[model] > limits["microusd"] for model in configured):
        raise SystemExit("BLOCKED: Review worst-case cost ceilings for every staging model")
    actual_models = {settings.DEFAULT_TEXT_MODEL_LIGHT, settings.DEFAULT_TEXT_MODEL_HARD,
                     settings.DEFAULT_IMAGE_MODEL}
    if not actual_models <= configured:
        raise SystemExit("BLOCKED: A runtime default model is missing from the staging allowlist")
    cgroup = Path("/sys/fs/cgroup")
    memory = (cgroup / "memory.max").read_text().strip()
    pids = (cgroup / "pids.max").read_text().strip()
    quota, period = (cgroup / "cpu.max").read_text().split()
    if (not memory.isdecimal() or not 0 < int(memory) <= 256 * 1024**2
            or not pids.isdecimal() or not 0 < int(pids) <= 64
            or not quota.isdecimal() or not 0 < int(quota) / int(period) <= 0.25):
        raise SystemExit("BLOCKED: Runtime exceeds approved staging resource limits")
    async with Redis.from_url(settings.REDIS_URL, decode_responses=True,
                             socket_connect_timeout=2, socket_timeout=2) as redis:
        budget = await redis.hgetall(BUDGET_KEY)
        if ("blocked" in budget or "in_flight" in budget
                or any(not budget.get(key, "").isdecimal() or int(budget[key]) > limit
                       or str(int(budget[key])) != budget[key] for key, limit in limits.items())):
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
        if not configured <= models:
            raise SystemExit("BLOCKED: a configured model is unavailable to the staging credential")
        print(json.dumps({"network_namespace": os.readlink("/proc/self/ns/net"),
                          "dns_records": len(addresses), "tls_verified": True,
                          "models": sorted(configured), "status": response.status_code,
                          "remaining_text": int(budget["text"]), "remaining_image": int(budget["image"]),
                          "remaining_microusd": int(budget["microusd"]), "memory_bytes": int(memory), "pids_max": int(pids), "cpu_quota": quota}))


if __name__ == "__main__":
    try:
        asyncio.run(run())
    except (OSError, ValueError, LookupError, TypeError, httpx.HTTPError, RedisError):
        raise SystemExit("BLOCKED: Staging network or model response check failed") from None
