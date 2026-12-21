"""Synthetic investigation, no provider and no historical customer rows."""
import asyncio
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy import delete, select

from app.config import settings
from app.marketing_copilot.api_contracts import ExecuteRequest
from app.marketing_copilot.api_errors import CopilotAPIError, ProviderUnavailable
from app.marketing_copilot.execution_store import ExecutionStore
from app.models import (
    MarketingRun, Project, ProjectBrand, ProviderSpendBudget, ProviderSpendReservation, User,
    WebSession, WorkspaceMessage, WorkspaceProviderUsage, WorkspaceThread,
)
from app.services import privacy_erasure, project_onboarding, web_auth, workspace_requests, workspace_results
from app.services.operation_resolution import InvestigationRequired, resolve_investigated
from app.web_workspace_dto import SubmitMessage, WebChatReply
from tests.postgresql_support import mvp_database
from tests.test_copilot_api_postgresql import payload, remove_actor


def test_rt_tg_03_ambiguous_stays_fenced(mvp_database):
    async def exercise():
        actor = int(uuid4().hex[:12], 16)
        async with mvp_database.begin() as db:
            user = User(first_name="Synthetic", telegram_id=actor)
            db.add(user)
            await db.flush()
            uid = user.id
        try:
            request = ExecuteRequest.model_validate(payload(message="Конверсия 3 из 10. Только формула и результат."))
            store = ExecutionStore(mvp_database, wait_seconds=0)
            token, _ = await store.claim(uid, request)
            await store.finish(uid, request, token)
            with pytest.raises(ProviderUnavailable):
                await store.claim(uid, request)
            with pytest.raises(ProviderUnavailable):
                await store.get(uid, request.request_key)
            async with mvp_database() as db:
                row = await db.get(MarketingRun, store.identity(uid, request.request_key))
                assert row.status == "ambiguous" and row.state_json == {}
                with pytest.raises(privacy_erasure.ErasureNeedsReview):
                    await privacy_erasure._purge_personal_account(db, await db.get(User, uid))
        finally:
            await remove_actor(mvp_database, actor)

    asyncio.run(exercise())


@pytest.mark.parametrize("rejected", [True, False], ids=["rejected", "lost"])
def test_profile_b_investigation(mvp_database, tmp_path, monkeypatch, rejected):
    journal = tmp_path / "journal"
    journal.touch(mode=0o600)
    monkeypatch.setattr(settings, "WEB_PRIVACY_ERASURE_JOURNAL", str(journal))
    monkeypatch.setattr(settings, "WEB_PRIVACY_ERASURE_JOURNAL_KEY", SecretStr("synthetic-journal-key-" * 2))
    monkeypatch.setattr(settings, "WEB_PRIVACY_ERASURE_MIRROR_SOCKET", "")
    monkeypatch.setattr(settings, "IMAGE_STORAGE_PATH", str(tmp_path / "images"))

    async def budget(db):
        row = await db.get(ProviderSpendBudget, 1)
        return row.held_microusd, row.charged_microusd

    async def exercise():
        thread, call = uuid4(), uuid4()
        async with mvp_database.begin() as db:
            before = await budget(db)
            user = User(first_name="Synthetic B")
            db.add(user)
            await db.flush()
            uid = user.id
            await web_auth.rotate_session(db, uid, None, "email")
            sid = await db.scalar(select(WebSession.id).where(WebSession.user_id == uid))
            await project_onboarding.initialize(db, uid)
            project = await db.scalar(select(Project).where(Project.default_for_user == uid))
            brand = await db.get(ProjectBrand, project.id)
            brand.product_description = "Rental of lanterns"
            db.add(WorkspaceThread(id=thread, project_id=project.id, org_id=project.org_id,
                                   created_by=uid, kind="copilot"))
        try:
            body = SubmitMessage(message="Конверсия 3 из 10?", revision=1,
                                 request_key="w-01939f6c-8a10-7c3e-9b1a-4d5e6f708192")
            async with mvp_database.begin() as db:
                mid, context, request = await workspace_requests.prepared(db, uid, thread, body, None)
            store = ExecutionStore(mvp_database)
            scope = context.scope
            token, _ = await store.claim_workspace(scope, request)
            rid = store.workspace_identity(uid, body.request_key, 1)
            async with mvp_database.begin() as db:
                row = await db.get(MarketingRun, rid)
                row.created_at = datetime.utcnow() - timedelta(days=90)
                db.add(WorkspaceProviderUsage(
                    call_id=call.hex, org_id=scope.org_id, project_id=scope.project_id,
                    request_id=mid, user_id=uid, kind="text", state="success", http_status=200,
                    requested_model="synthetic", input_tokens=2, output_tokens=40,
                    finished_at=datetime.now(timezone.utc),
                ))
                db.add(ProviderSpendReservation(call_id=call, kind="text", model="synthetic",
                                                max_microusd=100, input_rate=10**6, output_rate=10**6,
                                                charged_microusd=None))

            async def close(*, owner=uid, stopped=True, amount=42):
                async with mvp_database.begin() as db:
                    return await resolve_investigated(db, owner, mid, stopped=stopped,
                                                      reconciled_microusd={call.hex: amount})

            async def blocked():
                async with mvp_database() as db:
                    with pytest.raises(privacy_erasure.ErasureNeedsReview):
                        await privacy_erasure.erase_account(db, uid, sid)

            await blocked()
            with pytest.raises(InvestigationRequired):
                await close()  # running
            await store.finish(uid, request, token, workspace_scope=scope, rejected=rejected)
            with pytest.raises(InvestigationRequired):
                await close()  # unresolved hold
            async with mvp_database.begin() as db:
                # Model an already independently settled call, not a recovery action.
                cost = await db.get(ProviderSpendReservation, call)
                cost.charged_microusd = 42
            async with mvp_database() as db:
                await db.execute(delete(WorkspaceProviderUsage).where(WorkspaceProviderUsage.call_id == call.hex))
                with pytest.raises(InvestigationRequired):
                    await resolve_investigated(db, uid, mid, stopped=True, reconciled_microusd={})
            async with mvp_database() as db:
                usage = await db.get(WorkspaceProviderUsage, call.hex)
                usage.output_tokens += 1
                await db.flush()
                with pytest.raises(InvestigationRequired):
                    await resolve_investigated(db, uid, mid, stopped=True, reconciled_microusd={call.hex: 42})
            async with mvp_database() as db:
                usage = await db.get(WorkspaceProviderUsage, call.hex)
                cost = await db.get(ProviderSpendReservation, call)
                usage.state, usage.http_status, cost.charged_microusd = "not_sent", None, 0
                await db.flush()
                with pytest.raises(InvestigationRequired):
                    await resolve_investigated(db, uid, mid, stopped=True, reconciled_microusd={call.hex: 0})
                usage.input_tokens = usage.output_tokens = None
                await db.flush()
                if rejected:
                    # A returned quality rejection contradicts no dispatch.
                    with pytest.raises(InvestigationRequired):
                        await resolve_investigated(db, uid, mid, stopped=True, reconciled_microusd={call.hex: 0})
                else:
                    assert await resolve_investigated(db, uid, mid, stopped=True, reconciled_microusd={call.hex: 0})
                await db.rollback()
            for invalid in (dict(stopped=False), dict(owner=uid + 1), dict(amount=0)):
                with pytest.raises(InvestigationRequired):
                    await close(**invalid)
            async with mvp_database() as db:
                assert await resolve_investigated(db, uid, mid, stopped=True, reconciled_microusd={call.hex: 42})
                await db.rollback()
            await blocked()
            assert sorted(await asyncio.gather(close(), close())) == [False, True]
            assert not await close()
            with pytest.raises(CopilotAPIError):
                await store.finish(uid, request, token, WebChatReply(reply="Late", follow_up_question=None),
                                   workspace_scope=scope)
            with pytest.raises(ProviderUnavailable):
                await store.claim_workspace(scope, request)
            async with mvp_database() as db:
                message = await db.get(WorkspaceMessage, mid)
                assert message.core_claimed
                result = await workspace_results.inspect(db, message, uid, project=True)
                assert result.state == ("failed" if rejected else "ambiguous")
                assert result.snapshot is None
                usage = await db.get(WorkspaceProviderUsage, call.hex)
                usage.input_tokens += 1
                await db.flush()
                with pytest.raises(privacy_erasure.ErasureNeedsReview):
                    await privacy_erasure.erase_account(db, uid, sid)
                usage.state = "unknown"
                await db.flush()
                with pytest.raises(privacy_erasure.ErasureNeedsReview):
                    await privacy_erasure.erase_account(db, uid, sid)
                await db.rollback()

            async with mvp_database() as db:
                # A contradictory late snapshot must not override a reviewed rejection.
                message = await db.get(WorkspaceMessage, mid)
                receipt = await db.get(MarketingRun, rid)
                wire = WebChatReply(reply="Contradiction", follow_up_question=None).model_dump(mode="json")
                await workspace_results.store_snapshot(db, message, "completed", "CHAT_REPLY", wire,
                                                       receipt, graph=False)
                with pytest.raises(privacy_erasure.ErasureNeedsReview):
                    await privacy_erasure.erase_account(db, uid, sid)
                await db.rollback()

            # An erased identity can reappear from a pre-erasure backup.
            async with mvp_database() as db:
                await privacy_erasure.erase_account(db, uid, sid)
                assert await db.get(User, uid) is None
                if rejected:
                    await db.commit()
                else:
                    await db.rollback()  # restore DB state, retain external journal
            async with mvp_database.begin() as db:
                assert await privacy_erasure.reconcile_restored_accounts(db) == int(not rejected)
                assert await privacy_erasure.reconcile_restored_accounts(db) == 0
                assert await db.get(User, uid) is None
                assert await db.get(MarketingRun, rid) is None
                assert await db.get(WorkspaceProviderUsage, call.hex) is None
                assert (await db.get(ProviderSpendReservation, call)).charged_microusd == 42
                assert await budget(db) == before
        finally:
            async with mvp_database.begin() as db:
                await db.execute(delete(ProviderSpendReservation).where(ProviderSpendReservation.call_id == call))
                await db.execute(delete(MarketingRun).where(MarketingRun.user_id == uid))
                await db.execute(delete(Project).where(Project.default_for_user == uid))
                await db.execute(delete(User).where(User.id == uid))

    asyncio.run(exercise())
