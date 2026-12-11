"""Authenticated, tenant-scoped consumption and entitlements in disposable PostgreSQL."""
import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from types import SimpleNamespace
from uuid import UUID, uuid4

from app.config import settings
from app.db import get_session
from app.llm import usage_observer
from app.main import app
from app.models import Membership, OrganizationEntitlement, WorkspaceMessage, WorkspaceProviderUsage
from app.services import web_billing, web_product_activity, web_usage
from tests.postgresql_support import mvp_database
from tests.test_web_auth_postgresql import actors
from tests.test_web_documents_postgresql import login, seed_result
from tests.test_web_session_http import client, configured


def test_usage_counts_durable_calls_and_gates_new_work(mvp_database, actors, configured, monkeypatch):
    async def database():
        async with mvp_database() as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_session, database)
    monkeypatch.setattr(settings, "WEB_USAGE_ENABLED", True)
    monkeypatch.setattr(settings, "WEB_WORKSPACE_ENABLED", True)
    monkeypatch.setattr(app.state, "copilot_api", SimpleNamespace(reader=None), raising=False)

    async def run():
        async with client() as owner, client() as foreign:
            me = await login(owner, mvp_database, actors[0])
            assert me["features"]["usage"]
            await login(foreign, mvp_database, actors[1])
            org_id = UUID(me["memberships"][0]["organization"]["id"])
            project_id = UUID((await owner.get(f"/v2/orgs/{org_id}/projects")).json()["items"][0]["id"])
            usage_url = f"/v2/orgs/{org_id}/usage"
            assert (await foreign.get(usage_url)).status_code == 404
            async with mvp_database() as db:
                assert (await web_usage.summary(db, org_id, me["user"]["id"])).totals.calls == 0
            initial = await owner.get(usage_url)
            assert initial.status_code == 200, initial.text
            empty = initial.json()
            assert empty["totals"]["calls"] == 0
            assert empty["totals"]["input_tokens"] is None

            scope = SimpleNamespace(org_id=org_id, project_id=project_id, message_id=uuid4(), owner_id=me["user"]["id"])
            call_id, image_id, failed_id = [uuid4().hex for _ in range(3)]
            hooks = web_usage.workspace_usage_hooks(mvp_database, scope)
            with usage_observer.observe_usage(hooks):
                await asyncio.gather(*(usage_observer.started(call_id, "text", "requested", {"module_id": "strategy",
                                                     "run_id": "run-1", "module_execution_id": "execution-1"})
                                       for _ in range(2)))
                result = {"model": "actual-v1", "usage": {"input_tokens": 15, "output_tokens": 4,
                          "input_tokens_details": {"cached_tokens": 7}}}
                await usage_observer.finished(call_id, 200, result, sent=True, outcome="success")
                await usage_observer.finished(call_id, 200, {"model": "duplicate-terminal"}, sent=True, outcome="success")
                await usage_observer.started(image_id, "image", "image-model")
                await usage_observer.finished(image_id, 200, {"data": [{"b64_json": "sample"}]}, sent=True, outcome="success")
                await usage_observer.started(failed_id, "text", "requested")
                await usage_observer.finished(failed_id, None, None, sent=False, outcome="unknown")
                await usage_observer.started(uuid4().hex, "text", "requested")
            async with mvp_database() as db:
                receipt = await db.get(WorkspaceProviderUsage, call_id)
                assert (receipt.user_id, receipt.project_id, receipt.request_id) == (scope.owner_id, project_id, scope.message_id)
                assert (receipt.origin_channel, receipt.execution_route, receipt.run_id, receipt.execution_id) == (
                    "web", "strategy", "run-1", "execution-1",
                )
            counted = (await owner.get(usage_url)).json()
            assert counted["totals"] == {
                "requests": 0, "image_requests": 0, "calls": 3, "unresolved_calls": 1, "image_outputs": 1,
                "input_tokens": 15, "output_tokens": 4, "cached_input_tokens": 7,
                "projects_created": 1, "documents_created": 0, "responses_saved": 0,
            }
            assert {row["model"] for row in counted["models"]} == {None, "actual-v1"}
            assert (await owner.get(usage_url)).json()["totals"] == counted["totals"]

            thread = (await owner.post(f"/v2/projects/{project_id}/threads", json={"kind": "copilot"})).json()
            submit_url = "/v2/threads/" + thread["id"] + "/messages"
            await seed_result(mvp_database, project_id, org_id, scope.owner_id)
            async with mvp_database.begin() as db:
                db.add(OrganizationEntitlement(org_id=org_id, daily_requests=1))
            body = {"message": "Test", "revision": 1, "request_key": "w-01939f6c-8a10-7c3e-9b1a-4d5e6f708192"}
            capped = await owner.post(submit_url, json=body)
            assert capped.status_code == 429, capped.text
            assert capped.json()["quota"]["scope"] == "organization"
            assert int(capped.headers["Retry-After"]) == capped.json()["retry_after_seconds"] > 0
            async with mvp_database.begin() as db:
                policy = await db.get(OrganizationEntitlement, org_id)
                policy.daily_requests = 0
            paused = await owner.post(submit_url, json=body)
            assert paused.status_code == 429
            assert "Retry-After" not in paused.headers and "quota" not in paused.json()
            async with mvp_database.begin() as db:
                policy = await db.get(OrganizationEntitlement, org_id)
                policy.enabled = False
            assert (await owner.post(submit_url, json=body)).status_code == 403
            assert (await owner.get(usage_url)).json()["allowance"]["access_enabled"] is False
            monkeypatch.setattr(settings, "WEB_USAGE_ENABLED", False)
            assert (await owner.get(usage_url)).status_code == 404

            await login(owner, mvp_database, actors[0])
            end = datetime.now(timezone.utc) + timedelta(seconds=1)
            async with mvp_database() as db:
                activity = await web_product_activity.activity_totals(db, end - timedelta(hours=1), end)
            assert activity["first_ai_requests"] == activity["first_successful_results"] == 1
            assert activity["returning_sessions_retained"] >= 1
            assert activity["first_projects"] == activity["saved_request_failures"] == 0

    asyncio.run(run())


def test_beta_subscription_and_member_grants_are_durable(mvp_database, actors, configured, monkeypatch):
    async def database():
        async with mvp_database() as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_session, database)
    monkeypatch.setattr(settings, "WEB_USAGE_ENABLED", True)

    async def run():
        async with client() as owner:
            me = await login(owner, mvp_database, actors[0])
        org_id = UUID(me["memberships"][0]["organization"]["id"])
        user_id = me["user"]["id"]
        enable = web_billing.SubscriptionCommand(org_id=org_id, state="active", command_id=uuid4(), expected_revision=0)
        pause = web_billing.SubscriptionCommand(org_id=org_id, state="paused", command_id=uuid4(), expected_revision=1)

        async with mvp_database.begin() as db:
            assert (await web_billing.change_subscription(db, enable)).revision == 1
            db.add(OrganizationEntitlement(org_id=org_id, require_member_beta=True))
        async with mvp_database.begin() as db:
            assert (await web_billing.change_subscription(db, enable)).revision == 1
            assert not (await web_usage.allowance(db, org_id, user_id)).access_enabled
            await web_billing.grant_member_beta(db, org_id, user_id)
            assert (await web_usage.allowance(db, org_id, user_id)).access_enabled
        async with mvp_database.begin() as db:
            membership = await db.get(Membership, (org_id, user_id))
            membership.revoked_at = datetime.now(timezone.utc)
            await db.flush()
            assert not (await web_usage.allowance(db, org_id, user_id)).access_enabled
            membership.revoked_at = None
            await db.flush()
            assert not (await web_usage.allowance(db, org_id, user_id)).access_enabled
            await web_billing.grant_member_beta(db, org_id, user_id)
            assert (await web_usage.allowance(db, org_id, user_id)).access_enabled
            await web_billing.revoke_member_beta(db, org_id, user_id)
            assert not (await web_usage.allowance(db, org_id, user_id)).access_enabled
            await web_billing.grant_member_beta(db, org_id, user_id)
            assert (await web_billing.change_subscription(db, pause)).revision == 2
        async with mvp_database.begin() as db:
            with pytest.raises(web_billing.SubscriptionConflict):
                await web_billing.change_subscription(db, enable)
            projection = await web_usage.allowance(db, org_id, user_id)
            assert projection.subscription_state == "paused"
            assert not projection.access_enabled
            with pytest.raises(web_usage.UsageDenied):
                await web_usage.require_paid_dispatch(db, org_id, user_id)

    asyncio.run(run())


def test_member_cap_serializes_independent_workspace_threads(mvp_database, actors, configured, monkeypatch):
    async def database():
        async with mvp_database() as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_session, database)
    monkeypatch.setattr(settings, "WEB_USAGE_ENABLED", True)
    monkeypatch.setattr(settings, "WEB_WORKSPACE_ENABLED", True)
    monkeypatch.setattr(settings, "WEB_WORKSPACE_DAILY_LIMIT", 1)

    async def run():
        async with client() as owner:
            me = await login(owner, mvp_database, actors[0])
            org_id = UUID(me["memberships"][0]["organization"]["id"])
            project_id = (await owner.get(f"/v2/orgs/{org_id}/projects")).json()["items"][0]["id"]
            threads = [UUID((await owner.post(f"/v2/projects/{project_id}/threads", json={"kind": "copilot"})).json()["id"])
                       for _ in range(2)]
        uid = me["user"]["id"]
        first_has_lock = asyncio.Event()
        second_entered = asyncio.Event()

        async def submit(thread_id, *, first=False):
            if not first:
                await first_has_lock.wait()
                second_entered.set()
            async with mvp_database.begin() as db:
                await web_usage.admit_workspace_request(db, org_id, uid, image=False)
                if first:
                    first_has_lock.set()
                    await second_entered.wait()
                db.add(WorkspaceMessage(id=uuid4(), thread_id=thread_id, author_id=uid, seq=1,
                                        request_key=f"w-{uuid4()}", revision=1, input_json={}))

        admitted, blocked = await asyncio.wait_for(asyncio.gather(submit(threads[0], first=True), submit(threads[1]),
                                                            return_exceptions=True), timeout=12)
        assert admitted is None
        assert isinstance(blocked, web_usage.UsageDenied)
        assert blocked.quota[0] == "user"

    asyncio.run(run())
