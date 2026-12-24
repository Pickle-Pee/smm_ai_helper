"""Fail-closed spending reservation for every production provider POST."""

import asyncio
import json
import logging
from datetime import date
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError

from app.config import settings
from app.db import AsyncSessionLocal
from app.llm.provider_admission import ProviderBudgetExhausted, ProviderDispatchPaused
from app.models import ProviderSpendBudget, ProviderSpendReservation

log = logging.getLogger(__name__)
_PER_MILLION = 1_000_000
_MAX_RATE = 10**12
_MAX_AMOUNT = 10**15


def required():
    return settings.DEPLOYMENT_ENV == "production" or settings.PROVIDER_SPEND_GUARD_ENABLED


def _priced_usage(input_tokens, output_tokens, input_rate, output_rate):
    return (input_tokens * input_rate + output_tokens * output_rate + _PER_MILLION - 1) // _PER_MILLION


def _new_reservation(call_id, kind, payload):
    model = payload["model"]
    if len(model) > 120:
        raise ProviderDispatchPaused("Provider model has no reviewed price")
    if kind == "text":
        rates = settings.PROVIDER_TEXT_RATES_MICROUSD_PER_MILLION.get(model)
        if rates is None or any(not 0 < rate <= _MAX_RATE for rate in rates):
            raise ProviderDispatchPaused("Provider model has no reviewed price")
        input_rate, output_rate = rates
        # Text-only Responses requests use an overestimate based on serialized
        # bytes, including schemas, plus a framing allowance.
        upper_input = len(json.dumps(payload, ensure_ascii=True, separators=(",", ":"))) + 2048
        maximum = _priced_usage(upper_input, payload["max_output_tokens"], input_rate, output_rate)
    else:
        input_rate = output_rate = None
        maximum = settings.PROVIDER_IMAGE_MAX_POST_MICROUSD.get(model, 0)
    if not 0 < maximum <= _MAX_AMOUNT:
        raise ProviderDispatchPaused("Provider price is unavailable")
    return ProviderSpendReservation(
        call_id=UUID(call_id), kind=kind, model=model, max_microusd=maximum,
        input_rate=input_rate, output_rate=output_rate,
    )


async def reserve(call_id, kind, payload):
    reservation = _new_reservation(call_id, kind, payload)
    try:
        async with asyncio.timeout(3), AsyncSessionLocal() as db, db.begin():
            budget = await db.get(ProviderSpendBudget, 1, with_for_update=True)
            if budget is None or budget.blocked:
                raise ProviderDispatchPaused("Provider budget is closed")
            if budget.charged_microusd + budget.held_microusd + reservation.max_microusd > budget.limit_microusd:
                raise ProviderBudgetExhausted("Provider budget is exhausted")
            if await db.get(ProviderSpendReservation, reservation.call_id) is not None:
                raise ProviderDispatchPaused("Provider attempt already has a reservation")
            budget.held_microusd += reservation.max_microusd
            db.add(reservation)
    except (TimeoutError, SQLAlchemyError):
        raise ProviderDispatchPaused("Provider budget is unavailable") from None

    # Only the original transport can prove non-dispatch. Consume that
    # authority before any await, including a failed or cancelled COMMIT.
    first_observation = True

    async def finish(status, data, *, sent):
        nonlocal first_observation
        unsent = first_observation and sent is False and status is None and data is None
        first_observation = False
        return await _settle(call_id, status, data, unsent=unsent)

    return finish


def _matches_image_snapshot(model, actual):
    if not isinstance(actual, str) or not actual.startswith(model + "-"):
        return False
    suffix = actual[len(model) + 1:]
    try:
        return date.fromisoformat(suffix).isoformat() == suffix
    except ValueError:
        return False


def confirmed_image(model, data):
    # The approved ceiling covers one image POST, including a dated snapshot
    # returned by the provider for the requested alias. Text rates stay exact.
    if not isinstance(data, dict):
        return False
    actual = data.get("model")
    if actual is not None and actual != model and not _matches_image_snapshot(model, actual):
        return False
    images = data.get("data")
    return (isinstance(images, list) and len(images) == 1 and isinstance(images[0], dict)
            and any(isinstance(images[0].get(key), str) and images[0][key].strip()
                    for key in ("b64_json", "url")))


def _observed_charge(row, status, data, sent):
    if not sent:
        return 0
    if status is None or not 200 <= status < 300 or not isinstance(data, dict):
        return None
    if row.kind == "image":
        return row.max_microusd if confirmed_image(row.model, data) else None
    if data.get("model") is not None and data["model"] != row.model:
        return None
    usage = data.get("usage")
    if not isinstance(usage, dict):
        return None
    input_tokens, output_tokens = usage.get("input_tokens"), usage.get("output_tokens")
    if any(type(value) is not int or not 0 <= value <= 2**31 - 1 for value in (input_tokens, output_tokens)):
        return None
    amount = _priced_usage(input_tokens, output_tokens, row.input_rate, row.output_rate)
    return amount or None


async def settle(call_id, status, data, *, sent):
    """ID-only replay may supply a receipt, never authorization to release."""
    if sent is not True:
        status = data = None
    return await _settle(call_id, status, data, unsent=False)


async def _settle(call_id, status, data, *, unsent):
    # A connection loss during COMMIT may mean the first write succeeded.
    # Retry only the idempotent local transaction, never the network operation.
    for attempt in range(2):
        try:
            async with asyncio.timeout(3), AsyncSessionLocal() as db, db.begin():
                budget = await db.get(ProviderSpendBudget, 1, with_for_update=True)
                row = await db.get(ProviderSpendReservation, UUID(call_id))
                if budget is None or row is None:
                    log.error("Provider spend reservation missing call_id=%s", call_id)
                    return "missing"
                if row.charged_microusd is not None:
                    return "settled" if row.charged_microusd else "released"
                charge = _observed_charge(row, status, data, sent=not unsent)
                if charge is None:
                    log.warning("Provider spend held call_id=%s status=%s", call_id, status)
                    return "held"
                row.charged_microusd = charge
                budget.held_microusd -= row.max_microusd
                budget.charged_microusd += charge
                if charge > row.max_microusd:
                    budget.blocked = True
                    log.error("Provider usage exceeded reserve call_id=%s", call_id)
            return "settled" if charge else "released"
        except (TimeoutError, SQLAlchemyError) as error:
            log.error("Provider spend settlement unavailable call_id=%s attempt=%s error_type=%s",
                      call_id, attempt + 1, type(error).__name__)
    return "unconfirmed"
