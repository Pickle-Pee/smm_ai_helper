"""Operator recovery rehearsal. Only disposable synthetic personal projects."""
import asyncio
from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from app.marketing_copilot.api_errors import CopilotAPIError, ProviderUnavailable
from app.marketing_copilot.execution_store import ExecutionStore
from app.models import MarketingRun, Project, ProjectBrand, User, WorkspaceMessage, WorkspaceThread
from app.services import privacy_erasure, project_onboarding, workspace_requests, workspace_results
from app.web_workspace_dto import SubmitMessage, WebChatReply
from tests.postgresql_support import mvp_database


@pytest.mark.parametrize("evidence", ["accepted", "rejected", "orphan"])
def test_workspace_reconcile_without_provider_or_ledger(mvp_database, evidence):
    async def exercise():
        thread = uuid4()
        async with mvp_database.begin() as db:
            user = User(first_name="Synthetic")
            db.add(user)
            await db.flush()
            uid = user.id
            await project_onboarding.initialize(db, uid)
            project = await db.scalar(select(Project).where(Project.default_for_user == uid))
            brand = await db.get(ProjectBrand, project.id)
            brand.product_description = "Rental of lanterns"
            db.add(WorkspaceThread(id=thread, project_id=project.id, org_id=project.org_id,
                                   created_by=uid, kind="copilot"))
        try:
            body = SubmitMessage(message="Which metric?", revision=1,
                                 request_key="w-01939f6c-8a10-7c3e-9b1a-4d5e6f708192")
            async with mvp_database.begin() as db:
                mid, context, payload = await workspace_requests.prepared(db, uid, thread, body, None)
            store = ExecutionStore(mvp_database)
            scope = context.scope
            token, _ = await store.claim_workspace(scope, payload)
            rid = store.workspace_identity(uid, body.request_key, body.revision)
            reply = WebChatReply(reply="Returning customers", follow_up_question=None)
            if evidence != "orphan":
                await store.finish(uid, payload, token, reply if evidence == "accepted" else None,
                                   workspace_scope=scope, rejected=evidence == "rejected")
            async with mvp_database.begin() as db:
                row = await db.get(MarketingRun, rid)
                row.created_at = datetime.utcnow() - timedelta(days=14)

            async def inspect(*, rollback=False):
                async with mvp_database() as db:
                    await workspace_requests.lock_thread(db, uid, thread)
                    message = await db.get(WorkspaceMessage, mid)
                    outcome = await workspace_results.inspect(db, message, uid, project=True)
                    if rollback:
                        assert outcome.snapshot is not None
                        await db.rollback()
                        return
                    await db.commit()
                    return outcome

            if evidence == "orphan":
                # All original execution contexts are gone. Use only durable
                # evidence and the existing compare-and-set terminal operation.
                assert (await inspect()).state == "running"
                async with mvp_database() as db:
                    saved = await db.get(MarketingRun, rid)
                    message = await db.get(WorkspaceMessage, mid)
                    frozen = workspace_requests.context_of(message)
                    original = workspace_requests.copilot_payload(message.request_key, message.input_json)
                    assert saved.status == "running" and message.core_claimed
                    assert await workspace_results.snapshot_for(db, message) is None
                with pytest.raises(CopilotAPIError):
                    await store.finish(uid, original, "stale", workspace_scope=frozen.scope)
                await store.finish(uid, original, saved.state_json["token"], workspace_scope=frozen.scope)
                with pytest.raises(CopilotAPIError):
                    await store.finish(uid, original, token, reply, workspace_scope=frozen.scope)
            if evidence == "accepted":
                await inspect(rollback=True)  # failure after INSERT, before COMMIT
                async with mvp_database() as db:
                    assert await workspace_results.snapshot_for(db, await db.get(WorkspaceMessage, mid)) is None
                left, right = await asyncio.gather(inspect(), inspect())
                assert left.snapshot.id == right.snapshot.id
                assert workspace_results.decode_snapshot(left.snapshot) == reply
                assert (await store.claim_workspace(scope, payload)) == (None, reply)
            else:
                result = await inspect()
                assert result.state == ("failed" if evidence == "rejected" else "ambiguous")
                assert result.snapshot is None
                with pytest.raises(ProviderUnavailable):
                    await store.claim_workspace(scope, payload)
                async with mvp_database() as db:
                    with pytest.raises(privacy_erasure.ErasureNeedsReview):
                        await privacy_erasure._purge_personal_account(db, await db.get(User, uid))
            async with mvp_database() as db:
                _, pending, _ = await workspace_requests.prepared(db, uid, thread, body, None)
                assert pending is None
        finally:
            async with mvp_database.begin() as db:
                await db.execute(delete(MarketingRun).where(MarketingRun.user_id == uid))
                await db.execute(delete(Project).where(Project.default_for_user == uid))
                await db.execute(delete(User).where(User.id == uid))

    asyncio.run(exercise())
