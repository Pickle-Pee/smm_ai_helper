# app/llm/openai_images.py
from __future__ import annotations

import asyncio
import base64
import logging
from typing import Any, Dict, Optional

import httpx

from app.config import settings

log = logging.getLogger(__name__)


class ImageGenerationOutcomeUnknown(httpx.HTTPError):
    """The provider may have accepted the image POST and charged for it."""


def _is_gpt_image_model(model: str) -> bool:
    m = (model or "").lower()
    return m.startswith("gpt-image-")


def _is_verification_error(resp_text: str) -> bool:
    t = (resp_text or "").lower()
    return "must be verified" in t and "verify organization" in t


async def _download_image(url: str, timeout: httpx.Timeout) -> bytes:
    async with httpx.AsyncClient(timeout=timeout) as client:
        r = await client.get(url)
        r.raise_for_status()
        return r.content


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

    async def _call(model_to_use: str) -> bytes:
        payload: Dict[str, Any] = {
            "model": model_to_use,
            "prompt": prompt,
            "size": size,
        }
        if user:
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

        retries = max(0, settings.HTTP_RETRIES)
        async with httpx.AsyncClient(timeout=timeout) as client:
            for attempt in range(retries + 1):
                try:
                    resp = await client.post(url, headers=headers, json=payload)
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
        if resp.status_code == 408 or resp.status_code >= 500:
            raise ImageGenerationOutcomeUnknown("Provider did not confirm image generation")
        resp.raise_for_status()

        try:
            item = resp.json()["data"][0]
            if "b64_json" in item:
                image = base64.b64decode(item["b64_json"], validate=True)
            else:
                image = await _download_image(item["url"], timeout=timeout)
            if image:
                return image
        except (ValueError, TypeError, LookupError, httpx.HTTPError):
            pass
        raise ImageGenerationOutcomeUnknown("Provider did not return a usable image")

    # 1) Пытаемся основной моделью
    try:
        return await _call(model)
    except httpx.HTTPStatusError as e:
        resp = e.response
        body = resp.text if resp is not None else ""
        # 2) Fallback: если gpt-image-* требует verification — пробуем dall-e-3
        if resp is not None and resp.status_code == 403 and _is_verification_error(body):
            fallback_model = getattr(settings, "FALLBACK_IMAGE_MODEL", "dall-e-3")
            log.warning("Falling back to %s because org is not verified for %s", fallback_model, model)
            return await _call(fallback_model)
        raise
