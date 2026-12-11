"""Prove the delegated boundary before allowing it to enter shared execution."""

import asyncio
import os
from uuid import uuid4

import pytest
from redis.asyncio import Redis
from sqlalchemy import delete, select

from app.config import settings
from app.models import AccountLink, AccountLinkChallenge, ActiveAccountLink, EmailAuthProof
from app.llm.provider_admission import check_provider_admission
from app.marketing_copilot.api_contracts import ExecuteRequest, NeedsInputResponse, RunResponse, RunStatus
from app.marketing_copilot.application_contracts import CopilotRequest, ResultKind
from app.marketing_copilot.context_resolver import ContextEntry
from app.marketing_copilot.contracts import IntentKind
from app.marketing_copilot.factory import build_marketing_copilot_service
from app.marketing_copilot.http_context import brand_entries
from app.marketing_copilot.run_reader import GraphRunReader
from app.orchestration_runtime.service import GraphExecutionService
from app.workflows.queue import RedisWakeups
from app.marketing_copilot.execution_store import ExecutionStore
from app.models import MarketingRun, Project, ProjectBrand, User, WorkspaceMessage, WorkspaceResultSnapshot, WorkspaceThread
from app.services import account_linking as links, email_auth, web_auth, web_shared_history
from app.services import web_workspace_mentor, workspace_results
from app.services import workspace_telegram_delegation as delegation
from app.services.workspace_execution import WorkspaceAccessChanged, WorkspaceScope, require_scope, workspace_provider
from app.web_security import WebFailure, WebPrincipal
from tests.postgresql_support import mvp_database
from tests.test_copilot_experiments_flag import graph
from tests.test_strategy_builder_postgresql import drain, intent_model, state, strategy_context


PASSWORD = "fixture delegated password"
BROWSER_PROOF = "fixture verified browser"


def test_existing_workspace_scope_keeps_exact_persisted_contract():
    scope = WorkspaceScope(owner_id=4, org_id=uuid4(), project_id=uuid4(), thread_id=uuid4(),
                           message_id=uuid4(), request_key="web-key", revision=1, membership_version=2, brand_version=3)
    assert set(scope.model_dump(mode="json")) == {
        "owner_id", "org_id", "project_id", "thread_id", "message_id", "request_key",
        "revision", "membership_version", "brand_version",
    }
    assert WorkspaceScope.model_validate(scope.model_dump(mode="json")) == scope


@pytest.mark.parametrize("revoke_worker", [False, True])
def test_separate_actor_and_owner_fenced_by_grant_epoch_and_current_brand(mvp_database, monkeypatch, revoke_worker):
    redis_url = os.getenv("REDIS_TEST_URL")
    if not redis_url:
        pytest.skip("REDIS_TEST_URL required for delegated worker recovery")
    for name in ("WEB_API_ENABLED", "WEB_ACCOUNT_LINKING_ENABLED", "WEB_EMAIL_AUTH_ENABLED",
                 "WEB_WORKSPACE_ENABLED", "WEB_SHARED_HISTORY_ENABLED", "WEB_SHARED_HISTORY_WRITES_ENABLED"):
        monkeypatch.setattr(settings, name, True)

    async def verify():
        async def call(fn, *args, **kwargs):
            async with mvp_database.begin() as db:
                return await fn(db, *args, **kwargs)

        async def link(principal, actor):
            challenge = await call(links.start_email, principal.session.id, PASSWORD)
            await call(links.prove_telegram, challenge.secret, actor)
            await call(links.preview, challenge.secret, principal.session.id)
            return await call(links.confirm, challenge.secret, principal.session.id, confirmed=True)

        address = f"w3-delegated-{uuid4().hex}@example.test"
        actor, foreign_actor = [uuid4().int >> 80 for _ in range(2)]
        proof = await call(email_auth.start_registration, address, "Web owner", BROWSER_PROOF)
        web_grant = await call(email_auth.register, proof.token, BROWSER_PROOF, PASSWORD, None)
        principal = WebPrincipal(await call(web_auth.authenticate, web_grant.secret))
        resource_owner = principal.user_id
        async with mvp_database.begin() as db:
            sender, stranger = User(telegram_id=actor), User(telegram_id=foreign_actor)
            db.add_all([sender, stranger])
            await db.flush()
            author_id, foreign_id = sender.id, stranger.id
            project = await db.scalar(select(Project).where(Project.default_for_user == resource_owner))
            thread_id, other_thread = uuid4(), uuid4()
            db.add_all([WorkspaceThread(id=identity, project_id=project.id, org_id=project.org_id,
                                        created_by=resource_owner, title=label, kind="copilot")
                        for identity, label in ((thread_id, "Explicit continuation"), (other_thread, "Separate thread"))])
            project_id = project.id
            brand = await db.get(ProjectBrand, project_id)
            brand.product_description = "An authentic Workspace product"
        owners = (resource_owner, author_id, foreign_id)
        try:
            old_link = await link(principal, actor)
            assert (await call(web_shared_history.set_share, principal, thread_id)).active
            with pytest.raises(WorkspaceAccessChanged):
                await call(delegation.resolve, actor, thread_id)
            assert (await call(delegation.set_write_grant, principal, thread_id, True)).active
            approved = await call(delegation.resolve, actor, thread_id)
            assert approved.author_id == author_id and approved.resource_owner_id == resource_owner
            assert approved.telegram_actor_id == actor and approved.origin_channel == "telegram"
            assert approved.project_id == project_id and author_id != resource_owner
            assert await call(delegation.resolve, actor, thread_id, expected=approved) == approved
            async with mvp_database.begin() as db:
                message = WorkspaceMessage(id=uuid4(), thread_id=thread_id, author_id=author_id, seq=1,
                                           request_key="telegram-wire-key", revision=1, input_json={"message": "Test"})
                execution = delegation.execution_scope(approved, message)
                message.generation_context = {"scope": execution.model_dump(mode="json")}
                db.add(message)
            saved, _ = await call(require_scope, author_id, execution.model_dump(mode="json"))
            assert saved.id == execution.message_id and saved.author_id == author_id
            with pytest.raises(WorkspaceAccessChanged):
                await call(require_scope, resource_owner, execution)
            native_claim = execution.model_dump(mode="json", exclude={"delegation"})
            with pytest.raises(WorkspaceAccessChanged):
                await call(require_scope, author_id, native_claim)
            with workspace_provider(mvp_database, author_id, execution):
                await check_provider_admission()
            submitted = ExecuteRequest(request_key=execution.request_key, message="Test")
            store = ExecutionStore(mvp_database)
            token, replay = await store.claim_workspace(execution, submitted)
            assert token and replay is None
            assert (await call(delegation.set_write_grant, principal, thread_id, True)).active
            assert await call(delegation.resolve, actor, thread_id) == approved
            for caller, scope_id in ((foreign_actor, thread_id), (actor, other_thread)):
                with pytest.raises(WorkspaceAccessChanged):
                    await call(delegation.resolve, caller, scope_id)

            await call(web_shared_history.set_share, principal, other_thread)
            await call(delegation.set_write_grant, principal, other_thread, True)
            mentor_grant = await call(delegation.resolve, actor, other_thread)
            web_message_id = uuid4()
            web_scope = delegation.LinkedHistoryWorkspaceScope(
                **execution.model_dump(exclude={"delegation", "owner_id", "message_id", "request_key", "thread_id"}),
                owner_id=resource_owner, thread_id=other_thread, message_id=web_message_id, request_key=f"w-{uuid4()}",
                telegram_history_grant=mentor_grant,
            )
            assistant_id, run_id = uuid4(), uuid4().hex * 2
            payload = RunResponse(run_id=run_id, status=RunStatus.COMPLETED).model_dump(mode="json")
            async with mvp_database.begin() as db:
                db.add(WorkspaceMessage(id=web_message_id, thread_id=other_thread, author_id=resource_owner, seq=1,
                                        request_key=web_scope.request_key, revision=1, input_json={"message": "Research"},
                                        generation_context={"scope": web_scope.model_dump(mode="json")}))
                await db.flush()
                db.add(WorkspaceResultSnapshot(id=uuid4(), assistant_id=assistant_id, request_id=web_message_id,
                    thread_id=other_thread, seq=2, state="completed", kind="RUN", schema_version="copilot_api.v1",
                    writer_version="test", payload_hash=workspace_results.canonical_hash(payload), payload=payload,
                    run_id=run_id))
            assert await call(web_workspace_mentor.mentor_source, resource_owner, assistant_id) == (
                web_scope, run_id, assistant_id, True,
            )

            async with mvp_database.begin() as db:
                brand = await db.get(ProjectBrand, project_id)
                brand.version += 1
            assert await call(web_workspace_mentor.mentor_source, resource_owner, assistant_id) == (
                web_scope, run_id, assistant_id, False,
            )
            with pytest.raises(WorkspaceAccessChanged):
                await call(delegation.resolve, actor, thread_id, expected=approved)
            with pytest.raises(WorkspaceAccessChanged), workspace_provider(mvp_database, author_id, execution):
                await check_provider_admission()
            with pytest.raises(WorkspaceAccessChanged):
                await store.finish(author_id, submitted, token, NeedsInputResponse(code="clarification", alternatives=[["product"]]),
                                   workspace_scope=execution)
            rid = ExecutionStore.workspace_identity(author_id, execution.request_key, execution.revision)
            async with mvp_database() as db:
                receipt = await db.get(MarketingRun, rid)
                assert receipt.status == "ambiguous" and "response" not in receipt.state_json
            with pytest.raises(WorkspaceAccessChanged):
                await store.claim_workspace(execution, submitted)
            refreshed = await call(delegation.resolve, actor, thread_id)
            assert refreshed.brand_version > approved.brand_version

            assert not (await call(delegation.set_write_grant, principal, thread_id, False)).active
            assert (await call(web_shared_history.get_share, principal, thread_id)).active
            with pytest.raises(WorkspaceAccessChanged):
                await call(delegation.resolve, actor, thread_id)
            assert (await call(delegation.set_write_grant, principal, thread_id, True)).active
            restored = await call(delegation.resolve, actor, thread_id)
            assert restored.grant_version != refreshed.grant_version
            await call(links.unlink, principal.session.id, PASSWORD)
            with pytest.raises(WorkspaceAccessChanged):
                await call(delegation.resolve, actor, thread_id, expected=restored)
            web_grant = await call(email_auth.login, address, PASSWORD, None)
            principal = WebPrincipal(await call(web_auth.authenticate, web_grant.secret))
            assert await link(principal, actor) != old_link
            assert (await call(web_shared_history.set_share, principal, thread_id)).active
            with pytest.raises(WorkspaceAccessChanged):
                await call(delegation.resolve, actor, thread_id)

            from app.services import workspace_telegram_messages as messages

            await call(delegation.set_write_grant, principal, thread_id, True)
            current = await call(delegation.resolve, actor, thread_id)
            message_id, context, payload = await call(messages.prepare, current, 7301, "Continue this dialogue", None)
            assert context.scope.owner_id == author_id and context.scope.delegation.resource_owner_id == resource_owner
            assert context.brand["product_description"] == "An authentic Workspace product"
            duplicate = await call(messages.prepare, current, 7301, "Continue this dialogue", None)
            assert duplicate[0] == message_id and duplicate[2].request_key == payload.request_key
            with pytest.raises(WebFailure) as changed:
                await call(messages.prepare, current, 7301, "A different question", None)
            assert changed.value.code == "request_conflict"
            with pytest.raises(WebFailure) as busy:
                await call(messages.prepare, current, 7302, "Another turn while pending", None)
            assert busy.value.code == "thread_busy"
            async with mvp_database() as db:
                rows = (await db.scalars(select(WorkspaceMessage).where(WorkspaceMessage.thread_id == thread_id)
                                         .order_by(WorkspaceMessage.seq))).all()
                assert [row.seq for row in rows] == [1, 2]
                assert rows[1].id == message_id and rows[1].author_id == author_id

            queue = RedisWakeups(Redis.from_url(redis_url, decode_responses=True), key=f"w3-worker:{uuid4()}")
            try:
                model, executors, service = graph(mvp_database)
                service.queue = queue
                copilot = build_marketing_copilot_service(intent_model=intent_model(IntentKind.MARKETING_STRATEGY),
                    executor_registry=executors, graph_service=service, registry_version="1.3.0", experiments_enabled=False)
                facts = strategy_context()
                request = CopilotRequest(actor_id=author_id, request_id=payload.request_key, message=payload.message,
                    current_request=tuple(ContextEntry(f.input_key.value if f.input_key else f.label, f) for f in facts.known_facts),
                    brand_profile=brand_entries(context.brand), available_tools=facts.available_tools)
                scope = context.scope.model_dump(mode="json")
                with workspace_provider(mvp_database, author_id, scope):
                    started = await copilot.execute(request, workspace_scope=scope)
                assert started.kind is ResultKind.WORKFLOW_STARTED
                rid = started.workflow.run_id
                assert await queue.wait() is not None and not model.calls
                if revoke_worker:
                    await call(delegation.set_write_grant, principal, thread_id, False)
                await queue.client.delete(queue.key)
                replacement = GraphExecutionService(mvp_database, executors=executors, clock=service.clock)
                await drain(replacement, mvp_database, rid)
                run_row, _, artifacts = await state(mvp_database, rid)
                assert run_row.user_id == author_id and run_row.input_json["workspace_scope"] == scope
                if revoke_worker:
                    assert run_row.status in {"blocked", "failed"} and not artifacts and not model.calls
                else:
                    assert run_row.status == "completed" and artifacts and model.calls
                    calls = len(model.calls)
                    reader = GraphRunReader(mvp_database, replacement)
                    assert (await reader.get_for_owner(author_id, rid)).strategy is not None
                    assert len(model.calls) == calls
            finally:
                await queue.client.delete(queue.key)
                await queue.close()
        finally:
            async with mvp_database.begin() as db:
                audit = select(AccountLink.id).where(AccountLink.email_user_id == resource_owner)
                await db.execute(delete(EmailAuthProof).where(EmailAuthProof.email == address))
                await db.execute(delete(ActiveAccountLink).where(ActiveAccountLink.link_id.in_(audit)))
                await db.execute(delete(AccountLink).where(AccountLink.id.in_(audit)))
                await db.execute(delete(AccountLinkChallenge).where(AccountLinkChallenge.telegram_user_id.in_(owners)))
                await db.execute(delete(MarketingRun).where(MarketingRun.user_id.in_(owners)))
                await db.execute(delete(User).where(User.id.in_(owners)))

    asyncio.run(verify())
