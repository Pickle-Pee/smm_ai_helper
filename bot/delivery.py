"""Poll durable delivery claims. Telegram failures never invoke generation."""
import asyncio
import logging

import httpx
from aiogram import types
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter

from app.config import settings
from bot import copilot_contracts as dto
from bot.backend import actor_headers, fetch_image, service_headers
from bot.copilot_client import RUN_ID
from bot.copilot_flow import run_messages

log = logging.getLogger(__name__)


class _PermanentDeliveryError(Exception):
    """The notice cannot be rendered for this owner; retrying cannot help."""


class _RunNotReady(Exception):
    """The run is not terminal yet; a notice is only created at terminal state."""


async def _run_messages(client, base, actor, payload):
    # Read-only owner-scoped projection of persisted artifacts: no execution, no provider.
    run_id = payload.get("run_id")
    if not isinstance(run_id, str) or not RUN_ID.fullmatch(run_id):
        raise _PermanentDeliveryError()
    response = await client.get(base + f"/copilot/runs/{run_id}", headers=actor_headers(actor), timeout=30)
    if response.status_code == 404:
        raise _PermanentDeliveryError()
    response.raise_for_status()
    run = dto.RunResponse.model_validate_json(response.content)
    if run.run_id != run_id:
        raise _PermanentDeliveryError()
    if run.status in {dto.RunStatus.QUEUED, dto.RunStatus.RUNNING}:
        raise _RunNotReady()
    title = payload.get("title")
    return run_messages(run, title=title if isinstance(title, str) else None)


async def _send_run(bot, actor, messages, payload, ack):
    start = payload.get("sent_parts", 0)
    if type(start) is not int or not 0 <= start <= len(messages):
        start = 0
    ack["sent_parts"] = start
    sent = None
    for text, markup in messages[start:]:
        sent = await bot.send_message(actor, text, parse_mode=None, reply_markup=markup, request_timeout=30)
        # Explicit rate limits resume after the last confirmed message.
        ack["sent_parts"] += 1
    return sent


async def send_image_document(bot, actor, image):
    return await bot.send_document(actor, types.BufferedInputFile(image, filename="creative.png"), request_timeout=30)


async def deliver_once(bot, client):
    base = settings.API_BASE_URL.rstrip("/")
    headers = service_headers("delivery")
    response = await client.post(base + "/internal/delivery/v2/claim", headers=headers)
    response.raise_for_status()
    claim = response.json()
    if claim is None:
        return False
    actor, payload = claim["telegram_id"], claim["payload"]
    ack = {"claim_token": claim["claim_token"]}
    path = base + f"/internal/delivery/{claim['delivery_id']}"
    dispatching = False
    try:
        async with asyncio.timeout(60):
            kind = payload["kind"]
            if kind == "image":
                image = await fetch_image(client, f"/images/{payload['image_id']}.png", actor)
            elif kind == "copilot_run":
                messages = await _run_messages(client, base, actor, payload)
            else:
                markup = payload.get("reply_markup")
                markup = types.InlineKeyboardMarkup.model_validate(markup) if markup else None

            # Commit the fence before Telegram can see any part of this batch.
            dispatching = True
            response = await client.post(path + "/dispatch", json=ack, headers=headers)
            response.raise_for_status()
            if response.json().get("accepted") is not True:
                return False
            if kind == "image":
                sent = await send_image_document(bot, actor, image)
            elif kind == "copilot_run":
                sent = await _send_run(bot, actor, messages, payload, ack)
                if sent is None:
                    raise _PermanentDeliveryError()
            else:
                sent = await bot.send_message(actor, payload["text"], parse_mode=None,
                                              reply_markup=markup, request_timeout=30)
            ack["message_id"] = sent.message_id
            ack.pop("sent_parts", None)
    except TelegramRetryAfter as exc:
        ack.update(retryable=True, retry_after=min(3600, exc.retry_after))
    except (TelegramForbiddenError, TelegramBadRequest, _PermanentDeliveryError):
        ack["retryable"] = False
    except _RunNotReady:
        ack.update(retryable=True, retry_after=30)
    except Exception as exc:
        log.warning("Delivery failed delivery_id=%s error_type=%s", claim["delivery_id"], type(exc).__name__)
        if dispatching:
            # Unknown send outcome. Leave the durable fence for lease expiry.
            return False
        ack["retryable"] = True
    for attempt in range(2):
        try:
            result = await client.post(path + "/ack", json=ack, headers=headers)
            result.raise_for_status()
            if result.json().get("accepted") is True:
                return True
            log.warning("Delivery ACK not accepted delivery_id=%s", claim["delivery_id"])
            return False
        except (httpx.TransportError, httpx.HTTPStatusError) as exc:
            if attempt or (isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code < 500):
                raise


async def delivery_loop(bot, stop: asyncio.Event):
    async with httpx.AsyncClient(timeout=15) as client:
        while not stop.is_set():
            delay = 1
            try:
                if await deliver_once(bot, client):
                    continue
            except Exception as exc:
                log.warning("Delivery backend unavailable error_type=%s", type(exc).__name__)
                delay = 2
            try:
                await asyncio.wait_for(stop.wait(), timeout=delay)
            except TimeoutError:
                pass
