import asyncio
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import delete

from app.config import settings
from app.llm import monetary_guard, openai_images
from app.llm.provider_admission import ProviderDispatchPaused
from app.models import ProviderSpendBudget, ProviderSpendReservation
from tests.postgresql_support import mvp_database


async def set_envelope(sessions, limit):
    async with sessions() as db, db.begin():
        await db.execute(delete(ProviderSpendReservation))
        budget = await db.get(ProviderSpendBudget, 1)
        budget.limit_microusd = limit
        budget.held_microusd = budget.charged_microusd = 0
        budget.blocked = False


def test_production_budget_reserves_atomically_and_settles_once(mvp_database, monkeypatch):
    monkeypatch.setattr(monetary_guard, "AsyncSessionLocal", mvp_database)
    monkeypatch.setattr(settings, "PROVIDER_TEXT_RATES_MICROUSD_PER_MILLION", {"offline-text": (1_000_000, 1_000_000)})
    monkeypatch.setattr(settings, "PROVIDER_IMAGE_MAX_POST_MICROUSD", {"offline-image": 3_000})
    text_payload = {"model": "offline-text", "input": [{"role": "user", "content": "offline"}], "max_output_tokens": 30}
    image_payload = {"model": "offline-image"}

    async def run():
        await set_envelope(mvp_database, 3_000)
        try:
            ids = [uuid4().hex for _ in range(10)]
            admissions = await asyncio.gather(*(
                monetary_guard.reserve(call_id, "text" if index % 2 else "image",
                                       text_payload if index % 2 else image_payload)
                for index, call_id in enumerate(ids)
            ), return_exceptions=True)
            winners = [call_id for call_id, result in zip(ids, admissions) if callable(result)]
            assert len(winners) == 1
            assert all(callable(result) or isinstance(result, ProviderDispatchPaused) for result in admissions)
            winner, = winners
            async with mvp_database() as db:
                row = await db.get(ProviderSpendReservation, UUID(winner))
                budget = await db.get(ProviderSpendBudget, 1)
                assert 0 < budget.held_microusd == row.max_microusd <= budget.limit_microusd
                assert budget.charged_microusd == 0
            with pytest.raises(ProviderDispatchPaused):
                await monetary_guard.reserve(winner, row.kind, text_payload if row.kind == "text" else image_payload)
            await monetary_guard.settle(winner, None, None, sent=True)
            with pytest.raises(ProviderDispatchPaused):
                await monetary_guard.reserve(uuid4().hex, "image", image_payload)
            # Use an independently verified response to resolve the outstanding
            # reserve. Reprocessing the same response changes no counters.
            response = {"model": row.model, "usage": {"input_tokens": 20, "output_tokens": 5}, "data": [{"b64_json": "YQ=="}]}
            await asyncio.gather(*(monetary_guard.settle(winner, 200, response, sent=True) for _ in range(3)))
            async with mvp_database() as db:
                budget = await db.get(ProviderSpendBudget, 1)
                assert budget.held_microusd == 0
                assert budget.charged_microusd == (25 if row.kind == "text" else 3_000)
        finally:
            await set_envelope(mvp_database, 0)

    asyncio.run(run())


def test_image_transport_releases_unsent_attempt_and_retains_uncertain_attempt(mvp_database, monkeypatch):
    monkeypatch.setattr(monetary_guard, "AsyncSessionLocal", mvp_database)
    from tests.mock_provider import isolate_wire_test
    isolate_wire_test(monkeypatch)
    monkeypatch.setattr(settings, "PROVIDER_SPEND_GUARD_ENABLED", True)
    monkeypatch.setattr(settings, "PROVIDER_IMAGE_MAX_POST_MICROUSD", {"offline-image": 200})
    payload = {"model": "offline-image"}

    async def never_sent():
        raise httpx.ConnectError("synthetic connection failure")

    async def may_have_been_sent():
        raise httpx.ReadTimeout("synthetic response timeout")

    async def run():
        await set_envelope(mvp_database, 200)
        try:
            with pytest.raises(httpx.ConnectError):
                await openai_images._observed_image_post("offline-image", never_sent, spend_payload=payload)
            with pytest.raises(httpx.ReadTimeout):
                await openai_images._observed_image_post("offline-image", may_have_been_sent, spend_payload=payload)
            with pytest.raises(ProviderDispatchPaused):
                await openai_images._observed_image_post("offline-image", never_sent, spend_payload=payload)
            async with mvp_database() as db:
                budget = await db.get(ProviderSpendBudget, 1)
                assert budget.held_microusd == 200 and budget.charged_microusd == 0
        finally:
            await set_envelope(mvp_database, 0)

    asyncio.run(run())


@pytest.mark.parametrize("after_commit", [True, False])
def test_image_snapshot_settles_without_resubmission(mvp_database, monkeypatch, caplog, after_commit):
    from contextlib import asynccontextmanager
    from sqlalchemy.exc import OperationalError
    import logging

    caplog.set_level(logging.INFO, logger="app.llm.openai_images")
    from tests.mock_provider import isolate_wire_test
    isolate_wire_test(monkeypatch)
    monkeypatch.setattr(settings, "PROVIDER_SPEND_GUARD_ENABLED", True)
    monkeypatch.setattr(settings, "PROVIDER_IMAGE_MAX_POST_MICROUSD", {"offline-image": 200})
    posts = []
    attempts = []

    @asynccontextmanager
    async def interrupted():
        attempts.append(1)
        if len(attempts) == 2 and not after_commit:
            raise OperationalError("temporary", {}, Exception())
        async with mvp_database() as db:
            yield db
        if len(attempts) == 2:
            raise OperationalError("lost confirmation after commit", {}, Exception())

    monkeypatch.setattr(monetary_guard, "AsyncSessionLocal", interrupted)

    async def send():
        posts.append(1)
        return httpx.Response(200, headers={"x-request-id": "req_test"}, json={
            "model": "offline-image-2026-10-12", "data": [{"b64_json": "c2VjcmV0"}]})

    async def run():
        await set_envelope(mvp_database, 200)
        try:
            await openai_images._observed_image_post("offline-image", send, spend_payload={"model": "offline-image"})
            async with mvp_database() as db:
                budget = await db.get(ProviderSpendBudget, 1)
                assert budget.held_microusd == 0 and budget.charged_microusd == 200
            assert len(posts) == 1 and len(attempts) == 3
            assert "req_test" in caplog.text and "c2VjcmV0" not in caplog.text
        finally:
            await set_envelope(mvp_database, 0)

    asyncio.run(run())


def test_unrelated_model_or_uncertain_server_result_never_clears_hold():
    row = ProviderSpendReservation(kind="image", model="model", max_microusd=200)
    for status, data in [(500, None), (200, {"model": "model-other", "data": [{"b64_json": "YQ=="}]}),
                         (200, {"model": "model-2026-02-31", "data": [{"b64_json": "YQ=="}]}),
                         (200, {"data": [{}]}), (200, {"data": []}), (200, {"data": [{}, {}]})]:
        assert monetary_guard._observed_charge(row, status, data, True) is None


@pytest.mark.parametrize("kind", ["text", "image"])
@pytest.mark.parametrize("status", [None, 400, 408, 429, 500, 200])
def test_uncertain_reserve_cannot_be_released_by_replayed_unsent_flag(mvp_database, monkeypatch, kind, status):
    monkeypatch.setattr(monetary_guard, "AsyncSessionLocal", mvp_database)
    monkeypatch.setattr(settings, "PROVIDER_TEXT_RATES_MICROUSD_PER_MILLION", {"offline": (1_000_000, 1_000_000)})
    monkeypatch.setattr(settings, "PROVIDER_IMAGE_MAX_POST_MICROUSD", {"offline": 3000})
    payload = {"model": "offline", "max_output_tokens": 30}
    call_id = uuid4().hex

    async def run():
        await set_envelope(mvp_database, 10000)
        try:
            finish = await monetary_guard.reserve(call_id, kind, payload)
            assert await finish(status, {}, sent=True) == "held"
            assert await finish(None, None, sent=False) == "held"
            # A restarted consumer only knows the ID. A missing response cannot
            # prove that the original transport never dispatched.
            assert await monetary_guard.settle(call_id, None, None, sent=False) == "held"
            with pytest.raises(ProviderDispatchPaused):
                await monetary_guard.reserve(call_id, kind, payload)
            async with mvp_database() as db:
                row = await db.get(ProviderSpendReservation, UUID(call_id))
                budget = await db.get(ProviderSpendBudget, 1)
                assert row.charged_microusd is None
                assert budget.held_microusd == row.max_microusd > 0
                assert budget.charged_microusd == 0
        finally:
            await set_envelope(mvp_database, 0)

    asyncio.run(run())
