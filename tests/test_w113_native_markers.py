"""Native marker boundaries on disposable PostgreSQL with synthetic keys only."""
import asyncio
from datetime import datetime, timedelta
from secrets import token_hex
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy import delete, select, update

from app.config import settings
from app.marketing_copilot.api_contracts import ConversationResponse, ExecuteRequest
from app.marketing_copilot.api_errors import CopilotAPIError, ProviderUnavailable
from app.marketing_copilot.contracts import IntentKind
from app.marketing_copilot.execution_store import ExecutionStore
from app.models import MarketingRun, NativeMarkerKey, NativeOperationMarker, User
from app.services import native_operation_markers as markers
from app.services.chat_execution_service import ChatExecutionService
from app.services.project_context_service import ProjectContextService
from app.services.project_history_service import ProjectHistoryService
from app.workflows.schemas import StartImageRequest
from app.workflows.service import MarketingWorkflowService, WorkflowError
from tests.postgresql_support import mvp_database
from tests.test_copilot_api_postgresql import configured, payload, remove_actor
from tests.test_project_context_postgresql import seed, cleanup
from tests.test_module_executors import FakeModel


@pytest.fixture(scope="module")
def synthetic_key(mvp_database):
    key = SecretStr(token_hex(32))
    yield key

    async def release():
        async with mvp_database.begin() as db:
            # Remove our synthetic pin only after all test accounts are gone.
            await db.execute(delete(NativeMarkerKey).where(
                ~select(NativeOperationMarker.owner_id).exists()))
    asyncio.run(release())


@pytest.fixture(autouse=True)
def enabled(monkeypatch, synthetic_key):
    monkeypatch.setattr(settings, "NATIVE_OPERATION_MARKERS_ENABLED", True)
    monkeypatch.setattr(settings, "NATIVE_OPERATION_MARKER_KEY", synthetic_key)


def actor_id():
    return int(uuid4().hex[:12], 16)


@pytest.mark.parametrize("days,us", [(29, 0), (30, 0), (30, 1), (31, 0), (90, 0),
                                      (364, 0), (365, 0), (365, 1)])
@pytest.mark.parametrize("status", ["completed", "running", "ambiguous", "rejected_result"])
def test_marker_boundary(mvp_database, monkeypatch, days, us, status):
    async def run():
        clock = AsyncMock(return_value=datetime(2020, 1, 1))
        monkeypatch.setattr(markers, "utc_now", clock)
        actor, model = actor_id(), FakeModel()
        api = configured(mvp_database, IntentKind.POST_GENERATION, module_model=model)
        request = ExecuteRequest.model_validate(payload())
        owner, _ = await api._identity_context(actor)
        store = api.executions
        store.wait_seconds = 0
        try:
            if status == "completed":
                await api.execute(actor, request)
                assert len(model.calls) == 1
            else:
                token, _ = await store.claim(owner, request)
                if status != "running":
                    await store.finish(owner, request, token, rejected=status == "rejected_result")
            age = timedelta(days=days, microseconds=us)
            clock.return_value += age
            before = len(model.calls)
            if age > markers.RECEIPT_TTL:
                with pytest.raises(CopilotAPIError, match="not_found"):
                    await store.get(owner, request.request_key)
            if age > markers.MARKER_TTL or (age <= markers.RECEIPT_TTL and status == "completed"):
                await api.execute(actor, request)
            elif age <= markers.RECEIPT_TTL:
                with pytest.raises(ProviderUnavailable):
                    await api.execute(actor, request)
            else:
                with pytest.raises(CopilotAPIError, match="request_conflict"):
                    await api.execute(actor, request)
                async with mvp_database() as db:
                    assert await db.get(MarketingRun, store.identity(owner, request.request_key)) is None
                with pytest.raises(CopilotAPIError, match="not_found"):
                    await store.get(owner, request.request_key)
            assert len(model.calls) - before == int(age > markers.MARKER_TTL)
        finally:
            await remove_actor(mvp_database, actor)
    asyncio.run(run())


def test_parallel_claim_legacy_cleanup_and_deletion(mvp_database, monkeypatch):
    async def run():
        actor, other = actor_id(), actor_id()
        api = configured(mvp_database, IntentKind.POST_GENERATION)
        req = ExecuteRequest.model_validate(payload(request_key=f"tg:{actor}:{actor}:7"))
        owner, _ = await api._identity_context(actor)
        other_owner, _ = await api._identity_context(other)
        store = ExecutionStore(mvp_database, wait_seconds=0)
        try:
            monkeypatch.setattr(settings, "NATIVE_OPERATION_MARKERS_ENABLED", False)
            await store.claim(owner, req)
            rid = store.identity(owner, req.request_key)
            async with mvp_database.begin() as db:
                await db.execute(update(MarketingRun).where(MarketingRun.run_id == rid)
                                 .values(created_at=datetime.utcnow() - timedelta(days=31)))
            monkeypatch.setattr(settings, "NATIVE_OPERATION_MARKERS_ENABLED", True)
            results = await asyncio.gather(store.claim(other_owner, req),
                *(store.claim(owner, req.model_copy(update={"message": str(i)})) for i in range(5)),
                return_exceptions=True)
            assert results[0][0]
            assert all(isinstance(exc, CopilotAPIError) and exc.code == "request_conflict"
                       for exc in results[1:])
            async with mvp_database() as db:
                assert await db.get(MarketingRun, rid) is None
                tags = (await db.scalars(select(NativeOperationMarker.tag).where(
                    NativeOperationMarker.owner_id.in_([owner, other_owner])))).all()
                assert len(set(tags)) == 2 and all(len(tag) == 32 for tag in tags)
            fresh = ExecuteRequest.model_validate(payload())
            results = await asyncio.gather(*(store.claim(owner, fresh) for _ in range(5)), return_exceptions=True)
            assert sum(isinstance(item, ProviderUnavailable) for item in results) == 4
            assert sum(isinstance(item, tuple) and bool(item[0]) for item in results) == 1
            await remove_actor(mvp_database, actor)
            async with mvp_database() as db:
                assert await db.scalar(select(NativeOperationMarker.tag).where(
                    NativeOperationMarker.owner_id == owner)) is None
            new_owner, _ = await api._identity_context(actor)
            assert new_owner != owner
            # Delayed old Telegram events after erasure are a residual risk.
            assert (await store.claim(new_owner, req))[0]
        finally:
            await remove_actor(mvp_database, actor)
            await remove_actor(mvp_database, other)
    asyncio.run(run())


def test_cross_lane_and_key_pin(mvp_database, monkeypatch):
    async def run():
        actor, owner, sources = await seed(mvp_database)
        store = ExecutionStore(mvp_database)
        key = f"tg:{actor}:{actor}:1"
        req = ExecuteRequest(request_key=key, message="test message")
        try:
            token, _ = await store.claim(owner, req)
            await store.finish(owner, req, token, ConversationResponse())
            async with mvp_database.begin() as db:
                await db.execute(delete(MarketingRun).where(MarketingRun.run_id == store.identity(owner, key)))
            with pytest.raises(CopilotAPIError, match="request_conflict"):
                await ChatExecutionService(mvp_database)._claim(actor, key, "mark", f"tg:{actor}")
            with pytest.raises(WorkflowError):
                await MarketingWorkflowService(mvp_database).start_image(actor,
                    StartImageRequest(request_key=key, message="Synthetic banner"), {})
            context = ProjectContextService(mvp_database, ProjectHistoryService(mvp_database), model_call=AsyncMock())
            await context.switch(actor, actor, 0, sources[0])
            with pytest.raises(CopilotAPIError, match="request_conflict"):
                await context.message(actor, actor, 1, key, "new question")
            from app.models import ProjectDiscussionTurn, ProjectSession
            from sqlalchemy.exc import DBAPIError
            with pytest.raises(DBAPIError, match="native marker reader required"):
                async with mvp_database.begin() as db:
                    session_id = await db.scalar(select(ProjectSession.session_id).where(ProjectSession.owner_id == owner))
                    db.add(ProjectDiscussionTurn(turn_id=uuid4().hex, session_id=session_id,
                        actor_id=actor, request_key=key, fingerprint="legacy", question="legacy", status="running"))
            context.model_call.return_value = '{"reply":"Scoped answer"}'
            reply = await context.message(actor, actor, 1, f"tg:{actor}:{actor}:2", "fresh question")
            assert reply["reply"] == "Scoped answer"
            for bad in ("", token_hex(32)):
                monkeypatch.setattr(settings, "NATIVE_OPERATION_MARKER_KEY", SecretStr(bad))
                with pytest.raises(ProviderUnavailable):
                    await store.claim(owner, req)
        finally:
            await cleanup(mvp_database, owner)
    asyncio.run(run())


def test_abandon_only_the_preflight_token(mvp_database):
    async def run():
        actor = actor_id()
        api = configured(mvp_database, IntentKind.POST_GENERATION)
        owner, _ = await api._identity_context(actor)
        store = ExecutionStore(mvp_database, wait_seconds=0)
        req = ExecuteRequest.model_validate(payload())
        try:
            token, _ = await store.claim(owner, req)
            await store.abandon_validation(owner, req, "other")
            with pytest.raises(ProviderUnavailable):
                await store.claim(owner, req)
            await store.abandon_validation(owner, req, token)
            assert (await store.claim(owner, req))[0] != token
        finally:
            await remove_actor(mvp_database, actor)
    asyncio.run(run())


def test_personal_erasure_and_journal_replay(mvp_database, monkeypatch, tmp_path):
    from app.services import privacy_erasure, web_auth

    journal = tmp_path / "erasures"
    journal.touch(mode=0o600)
    monkeypatch.setattr(settings, "WEB_PRIVACY_ERASURE_JOURNAL", str(journal))
    monkeypatch.setattr(settings, "WEB_PRIVACY_ERASURE_JOURNAL_KEY", SecretStr(token_hex(32)))
    monkeypatch.setattr(settings, "WEB_PRIVACY_ERASURE_MIRROR_SOCKET", "")

    async def run():
        async with mvp_database.begin() as db:
            user = User()
            db.add(user)
            await db.flush()
            uid, created = user.id, user.created_at
            now, tag, _ = await markers.prepare(db, uid, ExecutionStore.identity(uid, "test"))
            await markers.remember(db, uid, tag, now)
            grant = await web_auth.rotate_session(db, uid, None, "email")
            session = await web_auth.authenticate(db, grant.secret)
        async with mvp_database.begin() as db:
            await privacy_erasure.erase_account(db, uid, session.id)
        assert tag.hex() not in journal.read_text()
        async with mvp_database.begin() as db:
            assert await db.get(NativeOperationMarker, (uid, tag)) is None
            db.add(User(id=uid, created_at=created))
            await db.flush()
            await markers.remember(db, uid, tag, now)
        async with mvp_database.begin() as db:
            assert await privacy_erasure.reconcile_restored_accounts(db) == 1
            assert await db.get(NativeOperationMarker, (uid, tag)) is None
    asyncio.run(run())


def test_revision_renews_receipt_and_abandon_restores_clock(mvp_database, monkeypatch):
    from app.marketing_copilot.api_contracts import NeedsInputResponse

    async def run():
        clock = AsyncMock(return_value=datetime(2020, 1, 1))
        monkeypatch.setattr(markers, "utc_now", clock)
        actor, other = actor_id(), actor_id()
        api = configured(mvp_database, IntentKind.POST_GENERATION)
        owner, _ = await api._identity_context(actor)
        other_owner, _ = await api._identity_context(other)
        store = api.executions
        req = ExecuteRequest.model_validate(payload())
        revised = req.model_copy(update={"message": "revised input"})
        try:
            token, _ = await store.claim(owner, req)
            clarification = NeedsInputResponse(code="missing", alternatives=[["product"]])
            await store.finish(owner, req, token, clarification)
            clock.return_value += timedelta(days=30)
            token, _ = await store.claim(owner, revised)
            await store.abandon_validation(owner, revised, token)
            assert await store.get(owner, req.request_key) == clarification
            async with mvp_database() as db:
                row = await db.get(MarketingRun, store.identity(owner, req.request_key))
                assert row.created_at == datetime(2020, 1, 1)
            token, _ = await store.claim(owner, revised)
            clock.return_value += timedelta(microseconds=1)
            await store.claim(other_owner, req)
            await store.finish(owner, revised, token, ConversationResponse())
            assert (await store.get(owner, req.request_key)).kind == "CONVERSATION"
        finally:
            await remove_actor(mvp_database, actor)
            await remove_actor(mvp_database, other)
    asyncio.run(run())


def test_mixed_reader_and_key_restore(mvp_database, monkeypatch, synthetic_key):
    from sqlalchemy.exc import DBAPIError
    from app.telegram_request_identity import COPILOT_EXECUTION, CHAT_EXECUTION, IMAGE_WORKFLOW

    async def run():
        actor, other = actor_id(), actor_id()
        model = FakeModel()
        api = configured(mvp_database, IntentKind.POST_GENERATION, module_model=model)
        owner, _ = await api._identity_context(actor)
        request = ExecuteRequest.model_validate(payload(request_key=f"tg:{actor}:{actor}:1"))
        rid = api.executions.identity(owner, request.request_key)
        try:
            await api.execute(actor, request)
            async with mvp_database.begin() as db:
                await db.execute(delete(MarketingRun).where(MarketingRun.run_id == rid))

            # A pre-marker binary has no transaction capability. Raw writes
            # emulate that protocol even if its own checks are absent.
            for lane in (COPILOT_EXECUTION, CHAT_EXECUTION, IMAGE_WORKFLOW):
                with pytest.raises(DBAPIError, match="native marker reader required"):
                    async with mvp_database.begin() as db:
                        db.add(MarketingRun(run_id=rid, user_id=owner, workflow_type=lane,
                            status="queued" if lane == IMAGE_WORKFLOW else "running"))

            monkeypatch.setattr(settings, "NATIVE_OPERATION_MARKERS_ENABLED", False)
            with pytest.raises(ProviderUnavailable):
                await api.execute(actor, request)
            with pytest.raises(ProviderUnavailable):
                await ChatExecutionService(mvp_database)._claim(actor, request.request_key, "mark", f"tg:{actor}")
            other_owner, _ = await api._identity_context(other)
            assert (await api.executions.claim(other_owner, request))[0]

            monkeypatch.setattr(settings, "NATIVE_OPERATION_MARKERS_ENABLED", True)
            monkeypatch.setattr(settings, "NATIVE_OPERATION_MARKER_KEY", SecretStr(""))
            with pytest.raises(ProviderUnavailable):
                await api.execute(actor, request)
            monkeypatch.setattr(settings, "NATIVE_OPERATION_MARKER_KEY", synthetic_key)
            with pytest.raises(CopilotAPIError, match="request_conflict"):
                await api.execute(actor, request)
            assert len(model.calls) == 1
            images = MarketingWorkflowService(mvp_database)
            result = await images.start_image(actor, StartImageRequest(
                request_key=f"tg:{actor}:{actor}:2", message="Synthetic banner"), {})
            # Worker status updates are not new Telegram admissions.
            assert await images.claim(result["jobs"][0]["job_id"])
        finally:
            await remove_actor(mvp_database, actor)
            await remove_actor(mvp_database, other)
    asyncio.run(run())
