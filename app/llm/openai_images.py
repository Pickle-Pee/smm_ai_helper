# app/llm/openai_images.py
from __future__ import annotations

import asyncio
import base64
import logging
import time
from uuid import uuid4
from typing import Any, Dict, Optional

import httpx

from app.config import settings
from app.llm import monetary_guard, spend_journal, usage_observer
from app.services.result_commit import complete_before_cancel
from app.llm.provider_retry import ambiguous_response
from app.llm.provider_admission import check_provider_admission
from app.llm.provider_payload import reject_service_credentials
from app.llm.staging_policy import live_staging_enabled, log_staging_post, record_staging_response, reserve_staging_post
from app.llm.telemetry import correlation_fields, safe_label, safe_provider_id
from app.services.safe_http import fetch_public

log = logging.getLogger(__name__)
MAX_IMAGE_DOWNLOAD_BYTES = 16 * 1024 * 1024


class ImageGenerationOutcomeUnknown(httpx.HTTPError):
    """The provider may have accepted the image POST and charged for it."""


def _is_gpt_image_model(model: str) -> bool:
    m = (model or "").lower()
    return m.startswith("gpt-image-")


def _is_verification_error(resp_text: str) -> bool:
    t = (resp_text or "").lower()
    return "must be verified" in t and "verify organization" in t


def _log_staging_result(response, model, started):
    try:
        data = response.json()
    except ValueError:
        data = None
    usage = data.get("usage") if isinstance(data, dict) else None
    tokens = {name: usage.get(name) for name in ("input_tokens", "output_tokens")
              if isinstance(usage, dict) and type(usage.get(name)) is int and usage[name] >= 0}
    log.info("Staging image model=%s status=%s request_id=%s elapsed_ms=%d usage=%s",
             model, response.status_code, safe_provider_id(response.headers.get("x-request-id"), "request"),
             round((time.monotonic() - started) * 1000), tokens)


async def _download_image(url: str) -> bytes:
    response = await fetch_public(url, max_bytes=MAX_IMAGE_DOWNLOAD_BYTES, https_only=True, accept="image/*")
    response.raise_for_status()
    return response.content


def _staging_image_received(response, model):
    if not response.is_success:
        return True  # HTTP failures go through the shared uncertainty check.
    try:
        data = response.json()
        return monetary_guard.confirmed_image(model, data) and bool(
            base64.b64decode(data["data"][0]["b64_json"], validate=True)
        )
    except (ValueError, TypeError, LookupError):
        return False


async def _observed_image_post(model, send, *, spend_payload=None, staging_request=None):
    call_id = uuid4().hex
    observed = await usage_observer.started(call_id, "image", model, correlation_fields())
    response = None
    sent = False
    finish_spend = ticket = None
    try:
        if observed:
            await check_provider_admission()
        if spend_payload is not None and monetary_guard.required():
            finish_spend = await monetary_guard.reserve(call_id, "image", spend_payload)
            await check_provider_admission()
        if staging_request is not None:
            request, payload = staging_request
            reservation, ticket = await reserve_staging_post(
                str(request.url), payload, len(request.content), call_id=call_id, stage="image",
            )
            log_staging_post(request, reservation)
        else:
            ticket = await spend_journal.standard(call_id, "image", spend_payload, "image")
        sent = True
        response = await send()
        if ticket is not None:
            await ticket.finish(response, _staging_image_received(response, model))
        if staging_request is not None and _staging_image_received(response, model):
            await record_staging_response(response, reservation)
        return response
    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
        sent = False
        raise
    finally:
        if ticket is not None and response is None:
            await ticket.lost()
        if observed or finish_spend is not None:
            status = response.status_code if response is not None else None
            try:
                data = response.json() if response is not None else None
            except ValueError:
                data = None
            outcome = "unknown" if response is None or ambiguous_response(response) else (
                "success" if response.is_success else "http_error")
            if outcome == "success" and not monetary_guard.confirmed_image(model, data):
                outcome = "unknown"

            async def record_receipts():
                if finish_spend is not None:
                    settlement = await finish_spend(status, data, sent=sent)
                    images = data.get("data") if isinstance(data, dict) else None
                    actual = data.get("model") if isinstance(data, dict) else None
                    usage = data.get("usage") if isinstance(data, dict) else None
                    counters = {key: usage[key] for key in ("input_tokens", "output_tokens")
                                if isinstance(usage, dict) and type(usage.get(key)) is int and usage[key] >= 0}
                    request_id = response.headers.get("x-request-id") if response is not None else None
                    log.info("Provider image call_id=%s sent=%s status=%s request_id=%s actual_model=%s outcome=%s "
                             "items=%s usage=%s settlement=%s", call_id, sent, status,
                             safe_provider_id(request_id, "request"), safe_label(actual), outcome,
                             len(images) if isinstance(images, list) else None, counters, settlement)
                if observed:
                    await usage_observer.finished(call_id, status, data, sent=sent, outcome=outcome)

            await complete_before_cancel(record_receipts())


async def generate_image(
    prompt: str,
    size: str,
    model: str,
    quality: str = "auto",
    *,
    user: Optional[str] = None,
) -> bytes:
    """
    Возвращает PNG/JPEG/WEBP как bytes.
    - Для gpt-image-* API всегда возвращает b64_json (response_format не передаем).
    - Для dall-e-3 / dall-e-2 можно просить b64_json.
    """
    url = f"{settings.OPENAI_BASE_URL.rstrip('/')}/images/generations"
    headers = {"Authorization": f"Bearer {settings.OPENAI_API_KEY}"}

    timeout = httpx.Timeout(settings.HTTP_TIMEOUT)

    staging = live_staging_enabled()

    async def _call(model_to_use: str) -> bytes:
        payload: Dict[str, Any] = {
            "model": model_to_use,
            "prompt": prompt,
            "size": size,
        }
        if user and not staging:
            payload["user"] = user

        if _is_gpt_image_model(model_to_use):
            # GPT image models:
            # - response_format НЕ поддерживается
            # - quality: low|medium|high|auto
            payload["quality"] = quality if quality in {"low", "medium", "high", "auto"} else "auto"
            # output_format можно задать, но по умолчанию png — ок
            # payload["output_format"] = "png"
        else:
            # dall-e-3 / dall-e-2:
            # - response_format поддерживается (url|b64_json)
            payload["response_format"] = "b64_json"
            # quality: standard|hd (dall-e-3), standard (dall-e-2)
            if model_to_use == "dall-e-3":
                payload["quality"] = "standard" if quality not in {"hd"} else "hd"
            else:
                payload["quality"] = "standard"

        retries = 0 if staging else max(0, settings.HTTP_RETRIES)
        reject_service_credentials(payload)
        client_options = {"trust_env": False} if staging else {}
        async with httpx.AsyncClient(timeout=timeout, **client_options) as client:
            for attempt in range(retries + 1):
                await check_provider_admission()
                try:
                    if staging:
                        request = client.build_request("POST", url, headers=headers, json=payload)
                        started = time.monotonic()
                        try:
                            resp = await _observed_image_post(
                                model_to_use, lambda: client.send(request), staging_request=(request, payload),
                            )
                        except httpx.TransportError:
                            log.warning("Staging image response unknown model=%s", model_to_use)
                            raise
                        _log_staging_result(resp, model_to_use, started)
                    else:
                        resp = await _observed_image_post(
                            model_to_use, lambda: client.post(url, headers=headers, json=payload), spend_payload=payload,
                        )
                except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
                    # These failures occur before the request can be sent.
                    if attempt == retries:
                        raise
                    await asyncio.sleep(settings.HTTP_BACKOFF * (2**attempt))
                except httpx.TransportError:
                    # Keep retryable transport errors out of the exception cause chain.
                    raise ImageGenerationOutcomeUnknown("Image generation response was not received") from None
                else:
                    break

        if resp.status_code >= 400:
            log.error("OpenAI images error status=%s", resp.status_code)
        if ambiguous_response(resp):
            raise ImageGenerationOutcomeUnknown("Provider did not confirm image generation")
        resp.raise_for_status()

        try:
            item = resp.json()["data"][0]
            if "b64_json" in item:
                image = base64.b64decode(item["b64_json"], validate=True)
            elif not staging:
                image = await _download_image(item["url"])
            else:
                image = b""
            if image:
                return image
        except (ValueError, TypeError, LookupError, OSError, httpx.HTTPError):
            pass
        raise ImageGenerationOutcomeUnknown("Provider did not return a usable image")

    try:
        return await _call(model)
    except httpx.HTTPStatusError as exc:
        response = exc.response
        fallback_model = settings.FALLBACK_IMAGE_MODEL.strip()
        if (not staging and fallback_model and fallback_model != model and response.status_code == 403
                and _is_verification_error(response.text)):
            log.warning("Falling back to %s because org is not verified for %s", fallback_model, model)
            return await _call(fallback_model)
        raise
