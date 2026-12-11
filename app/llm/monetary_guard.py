"""Fail-closed spending reservation for every production provider POST."""

import asyncio
import json
import logging
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError

from app.config import settings
from app.db import AsyncSessionLocal
from app.llm.provider_admission import ProviderDispatchPaused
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
            if budget is None or budget.blocked or (
                budget.charged_microusd + budget.held_microusd + reservation.max_microusd > budget.limit_microusd
            ):
                raise ProviderDispatchPaused("Provider budget is closed or exhausted")
            if await db.get(ProviderSpendReservation, reservation.call_id) is not None:
                raise ProviderDispatchPaused("Provider attempt already has a reservation")
            budget.held_microusd += reservation.max_microusd
            db.add(reservation)
    except (TimeoutError, SQLAlchemyError):
        raise ProviderDispatchPaused("Provider budget is unavailable") from None


def _observed_charge(row, status, data, sent):
    if not sent:
        return 0
    if status is None or not 200 <= status < 300 or not isinstance(data, dict):
        return None
    actual_model = data.get("model")
    if actual_model is not None and actual_model != row.model:
        return None
    if row.kind == "image":
        images = data.get("data")
        # Keep the reviewed ceiling for a completed image. Output token counters
        # alone are insufficient to establish the charge for all image models.
        return row.max_microusd if isinstance(images, list) and len(images) == 1 else None
    usage = data.get("usage")
    if not isinstance(usage, dict):
        return None
    input_tokens, output_tokens = usage.get("input_tokens"), usage.get("output_tokens")
    if any(type(value) is not int or not 0 <= value <= 2**31 - 1 for value in (input_tokens, output_tokens)):
        return None
    amount = _priced_usage(input_tokens, output_tokens, row.input_rate, row.output_rate)
    return amount or None


async def settle(call_id, status, data, *, sent):
    try:
        async with asyncio.timeout(3), AsyncSessionLocal() as db, db.begin():
            budget = await db.get(ProviderSpendBudget, 1, with_for_update=True)
            row = await db.get(ProviderSpendReservation, UUID(call_id))
            if budget is None or row is None or row.charged_microusd is not None:
                return
            charge = _observed_charge(row, status, data, sent)
            if charge is None:
                return
            row.charged_microusd = charge
            budget.held_microusd -= row.max_microusd
            budget.charged_microusd += charge
            if charge > row.max_microusd:
                budget.blocked = True
                log.error("Provider usage exceeded reserve call_id=%s", call_id)
    except (TimeoutError, SQLAlchemyError) as error:
        # Any failed settlement retains the reservation. Never replay a POST in
        # order to recover a missing local settlement.
        log.error("Provider spend settlement unavailable call_id=%s error_type=%s", call_id, type(error).__name__)
