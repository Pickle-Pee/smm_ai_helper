"""Exercise the existing graph worker using verified Web scope and fake providers."""
import asyncio
import os
from uuid import uuid4

import pytest
from redis.asyncio import Redis
from sqlalchemy import delete, func, select, update

from app.marketing_copilot.api_errors import CopilotAPIError
from app.marketing_copilot.application_contracts import CopilotRequest, ResultKind
from app.marketing_copilot.context_resolver import ContextEntry
from app.marketing_copilot.contracts import IntentKind
from app.marketing_copilot.factory import build_marketing_copilot_service
from app.marketing_copilot.http_context import brand_entries
from app.marketing_copilot.run_reader import GraphRunReader
from app.models import Membership, Organization, Project, ProjectBrand, User, WorkflowDelivery, WorkspaceMessage, WorkspaceThread
from app.orchestration_runtime.service import GraphExecutionService
from app.services.project_history_service import ProjectHistoryService
from app.services.workspace_execution import SCOPE_KEY, WorkspaceAccessChanged, build_execution_context, require_scope, workspace_provider
from app.workflows.queue import RedisWakeups
from tests.postgresql_support import mvp_database
from tests.test_copilot_experiments_flag import graph
from tests.test_strategy_builder_postgresql import cleanup, drain, intent_model, state, strategy_context


@pytest.mark.parametrize("outcome", ["complete", "linked", "revoked", "view_only", "stale_brand"])
def test_worker_uses_web_scope_after_restart(mvp_database, outcome):
    url = os.getenv("REDIS_TEST_URL")
    if not url:
        pytest.skip("REDIS_TEST_URL is required for the Redis/worker test")

    async def run():
        org_id, project_id, thread_id, message_id = (uuid4() for _ in range(4))
        request_key = "w-01939f6c-8a10-7c3e-9b1a-4d5e6f708192"
        queued = RedisWakeups(Redis.from_url(url, decode_responses=True), key=f"w2-test:{uuid4()}")
        async with mvp_database.begin() as db:
            user = User(telegram_id=int(uuid4().hex[:12], 16) if outcome == "linked" else None)
            db.add(user)
            await db.flush()
            uid, actor = user.id, user.telegram_id
            db.add(Organization(id=org_id, name="Workspace", kind="team"))
            await db.flush()
            db.add(Membership(org_id=org_id, user_id=uid, role="editor"))
            db.add(Project(id=project_id, name="Marketing", org_id=org_id, created_by=uid))
            await db.flush()
            db.add(ProjectBrand(project_id=project_id, org_id=org_id, brand_name="Brand", product_description="Scheduling software"))
            db.add(WorkspaceThread(id=thread_id, org_id=org_id, project_id=project_id, created_by=uid, kind="copilot"))
            await db.flush()
            db.add(WorkspaceMessage(id=message_id, thread_id=thread_id, author_id=uid, seq=1,
                                    revision=1, request_key=request_key, input_json={"message": "Build a strategy"}))
        rid = None
        try:
            async with mvp_database.begin() as db:
                context = await build_execution_context(db, uid, message_id)
            scope = context.scope.model_dump(mode="json")
            async with mvp_database.begin() as db:
                with pytest.raises(WorkspaceAccessChanged):
                    await require_scope(db, uid, {**scope, "brand_version": 2})
                with pytest.raises(WorkspaceAccessChanged):
                    await build_execution_context(db, uid + 1, message_id)

            model, executors, service = graph(mvp_database)
            service.queue = queued
            copilot = build_marketing_copilot_service(intent_model=intent_model(IntentKind.MARKETING_STRATEGY),
                executor_registry=executors, graph_service=service, registry_version="1.3.0", experiments_enabled=False)
            facts = strategy_context()
            request = CopilotRequest(actor_id=uid, request_id=request_key, message=context.submitted["message"],
                current_request=tuple(ContextEntry(f.input_key.value if f.input_key else f.label, f) for f in facts.known_facts),
                brand_profile=brand_entries(context.brand), available_tools=facts.available_tools)
            with workspace_provider(mvp_database, uid, scope):
                result = await copilot.execute(request, workspace_scope=scope)
            assert result.kind is ResultKind.WORKFLOW_STARTED
            rid = result.workflow.run_id
            assert await queued.wait() is not None
            assert not model.calls
            if outcome in {"revoked", "view_only", "stale_brand"}:
                async with mvp_database.begin() as db:
                    if outcome == "revoked":
                        await db.execute(update(Membership).where(Membership.org_id == org_id).values(revoked_at=func.now()))
                    elif outcome == "view_only":
                        await db.execute(update(Membership).where(Membership.org_id == org_id).values(role="viewer"))
                    else:
                        await db.execute(update(ProjectBrand).where(ProjectBrand.project_id == project_id).values(version=2))

            # A fresh worker/service recovers the persisted queue after Redis hints disappear.
            await queued.client.delete(queued.key)
            replacement = GraphExecutionService(mvp_database, executors=executors, clock=service.clock)
            await drain(replacement, mvp_database, rid)
            run_row, _, artifacts = await state(mvp_database, rid)
            assert run_row.input_json[SCOPE_KEY] == scope
            if outcome in {"revoked", "view_only", "stale_brand"}:
                assert run_row.status in {"blocked", "failed"} and not artifacts and not model.calls
            else:
                assert run_row.status == "completed" and artifacts and model.calls
                calls = len(model.calls)
                reader = GraphRunReader(mvp_database, replacement)
                assert (await reader.get_for_owner(uid, rid)).strategy is not None
                with pytest.raises(CopilotAPIError):
                    await reader.get_for_owner(uid + 1, rid)
                assert len(model.calls) == calls
                if actor is not None:
                    with pytest.raises(CopilotAPIError):
                        await reader.get(actor, rid)
                    assert not (await reader.recent(actor)).items
                    async with mvp_database.begin() as db:
                        with pytest.raises(CopilotAPIError):
                            await ProjectHistoryService(None).authorize(db, actor, "g:" + rid)
            async with mvp_database() as db:
                notices = await db.scalar(select(func.count()).select_from(WorkflowDelivery).where(
                    WorkflowDelivery.payload_json["run_id"].astext == rid))
                assert notices == 0
        finally:
            await queued.client.delete(queued.key)
            await queued.close()
            async with mvp_database.begin() as db:
                await db.execute(delete(Organization).where(Organization.id == org_id))
            if rid is not None:
                await cleanup(mvp_database, rid, uid)
            else:
                async with mvp_database.begin() as db:
                    await db.execute(delete(User).where(User.id == uid))

    asyncio.run(run())
