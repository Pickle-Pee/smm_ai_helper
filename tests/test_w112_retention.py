"""Native replay boundary in a disposable database, with a fixed UTC clock."""
import asyncio
from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import update

from app.marketing_copilot import execution_store
from app.marketing_copilot.api_contracts import ExecuteRequest
from app.marketing_copilot.api_errors import ProviderUnavailable
from app.marketing_copilot.contracts import IntentKind
from app.models import MarketingRun
from tests.postgresql_support import mvp_database
from tests.test_copilot_api_postgresql import configured, payload, remove_actor
from tests.test_module_executors import FakeModel


class Clock(datetime):
    @classmethod
    def utcnow(cls):
        return datetime(2026, 12, 1)


@pytest.mark.parametrize("days,extra_us", [(29, 0), (30, 0), (30, 1), (31, 0), (90, 0), (365, 0)])
@pytest.mark.parametrize("state", ["completed", "running", "ambiguous"])
def test_native_replay_boundary(mvp_database, monkeypatch, days, extra_us, state):
    monkeypatch.setattr(execution_store, "datetime", Clock)

    async def check():
        actor = int(uuid4().hex[:12], 16)
        model = FakeModel()
        api = configured(mvp_database, IntentKind.POST_GENERATION, module_model=model)
        request = ExecuteRequest.model_validate(payload())
        owner, _ = await api._identity_context(actor)
        store = api.executions
        store.wait_seconds = 0
        try:
            if state == "completed":
                await api.execute(actor, request)
                assert len(model.calls) == 1
            else:
                token, _ = await store.claim(owner, request)
                if state == "ambiguous":
                    await store.finish(owner, request, token)
            age = timedelta(days=days, microseconds=extra_us)
            rid = store.identity(owner, request.request_key)
            async with mvp_database.begin() as db:
                row = await db.get(MarketingRun, rid)
                assert row.status == state
                await db.execute(update(MarketingRun).where(MarketingRun.run_id == rid)
                                 .values(created_at=Clock.utcnow() - age))
            expired = age > timedelta(days=30)
            before = len(model.calls)
            if expired or state == "completed":
                await api.execute(actor, request)
            else:
                with pytest.raises(ProviderUnavailable):
                    await api.execute(actor, request)
            assert len(model.calls) - before == int(expired)
        finally:
            await remove_actor(mvp_database, actor)

    asyncio.run(check())
