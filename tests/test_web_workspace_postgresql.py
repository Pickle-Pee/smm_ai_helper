"""The W2 thread routes use the real browser boundary and disposable PostgreSQL."""
import asyncio
from datetime import datetime, timezone
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, func, select, update

from app.config import settings
from app.db import get_session
from app.main import app
from app.models import Membership, Organization, Project, User, WebSession, WorkspaceMessage, WorkspaceThread
from app.services import web_auth
from app.web_security import SESSION
from tests.postgresql_support import mvp_database
from tests.test_web_session_http import ORIGIN, client, configured


def test_workspace_access_idempotency_and_history(mvp_database, configured, monkeypatch):
    async def database():
        async with mvp_database() as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_session, database)
    monkeypatch.setattr(settings, "WEB_WORKSPACE_ENABLED", True)

    async def browser_session(db, browser, uid):
        grant = await web_auth.rotate_session(db, uid, None, "email")
        browser.headers["Origin"] = ORIGIN
        browser.cookies.set(SESSION, grant.secret, domain="browser.test", path="/")

    async def authorize(browser):
        response = await browser.get("/v2/auth/csrf")
        assert response.status_code == 200, response.text
        browser.headers["X-CSRF-Token"] = response.json()["csrf_token"]

    async def run():
        org_id, project_id, other_project_id = uuid4(), uuid4(), uuid4()
        collection = f"/v2/projects/{project_id}/threads"
        async with client() as owner, client() as other_device, client() as viewer, client() as foreign, client() as guest:
            async with mvp_database.begin() as db:
                users = [User(first_name=name) for name in ("Owner", "Viewer", "Foreign")]
                db.add_all(users)
                await db.flush()
                owner_id, viewer_id, foreign_id = [user.id for user in users]
                assert all(user.telegram_id is None for user in users)
                db.add(Organization(id=org_id, kind="team", name="W2 test"))
                await db.flush()
                db.add_all([Membership(org_id=org_id, user_id=owner_id, role="owner"),
                            Membership(org_id=org_id, user_id=viewer_id, role="viewer")])
                db.add_all([Project(id=pid, org_id=org_id, name=name, created_by=owner_id)
                            for pid, name in ((project_id, "Workspace"), (other_project_id, "Separate project"))])
                await browser_session(db, owner, owner_id)
                await browser_session(db, other_device, owner_id)
                await browser_session(db, viewer, viewer_id)
                await browser_session(db, foreign, foreign_id)
            try:
                assert (await guest.get(collection)).status_code == 401
                assert (await foreign.get(collection)).status_code == 404
                assert (await owner.post(collection, json={"kind": "copilot"})).json()["code"] == "csrf_failed"
                for browser in (owner, other_device, viewer, foreign):
                    await authorize(browser)
                assert (await viewer.post(collection, json={"kind": "copilot"})).json()["code"] == "forbidden"
                assert (await foreign.post(collection, json={"kind": "copilot"})).status_code == 404
                assert (await owner.post(collection, json={"kind": "chat"})).json()["code"] == "feature_disabled"
                assert (await owner.post(collection, json={"kind": "copilot", "title": "   "})).status_code == 422
                assert (await owner.post(collection, json={"kind": "copilot", "title": None})).status_code == 422
                assert (await owner.post(collection, json={"kind": "copilot", "author_id": foreign_id})).status_code == 422
                monkeypatch.setattr(settings, "WEB_WORKSPACE_ENABLED", False)
                assert (await owner.get(collection)).status_code == 404
                assert (await owner.post(collection, json={"kind": "copilot"})).json()["code"] == "feature_disabled"
                monkeypatch.setattr(settings, "WEB_WORKSPACE_ENABLED", True)

                key = {"Idempotency-Key": str(uuid4())}
                replies = await asyncio.gather(owner.post(collection, headers=key, json={"kind": "copilot"}),
                                               other_device.post(collection, headers=key, json={"kind": "copilot"}))
                assert sorted(reply.status_code for reply in replies) == [200, 201], [r.text for r in replies]
                first = replies[0].json()
                assert first == replies[1].json()
                assert first["schema_version"] == "web_api.v2"
                assert first["created_by"] == {"id": owner_id, "display_name": "Owner", "is_self": True}
                assert first["last_seq"] == 0 and first["in_flight"] is None
                assert (await owner.post(collection, headers=key, json={"kind": "copilot", "title": "Changed"})).json()["code"] == "idempotency_conflict"
                duplicate = await owner.post(f"/v2/projects/{other_project_id}/threads", headers=key, json={"kind": "copilot"})
                assert duplicate.status_code == 409 and duplicate.json()["code"] == "idempotency_conflict"
                assert (await owner.post(collection, json={"kind": "copilot", "title": "Another"})).status_code == 201
                async with mvp_database.begin() as db:
                    await db.execute(update(WorkspaceThread).where(WorkspaceThread.project_id == project_id)
                                     .values(updated_at=datetime(2026, 12, 8, tzinfo=timezone.utc)))
                page = (await viewer.get(collection, params={"limit": 1})).json()
                next_page = (await viewer.get(collection, params={"limit": 1, "cursor": page["next_cursor"]})).json()
                assert page["items"][0]["id"] < next_page["items"][0]["id"] and next_page["next_cursor"] is None
                assert (await viewer.get(collection, params={"cursor": "not-a-cursor"})).status_code == 422

                thread_id = UUID(first["id"])
                target = f"/v2/threads/{thread_id}"
                messages = target + "/messages"
                assert (await foreign.get(target)).status_code == (await foreign.get(messages)).status_code == 404
                detail = (await viewer.get(target)).json()
                assert detail["id"] == first["id"] and not detail["created_by"]["is_self"]
                assert (await viewer.get(messages)).json()["items"] == []
                request_key = "w-01939f6c-8a10-7c3e-9b1a-4d5e6f708192"
                async with mvp_database.begin() as db:
                    for seq, revision, request in ((1, 1, request_key), (3, 2, request_key),
                                                    (5, 1, "w-01939f6c-8a10-7c3e-9b1a-4d5e6f708193")):
                        db.add(WorkspaceMessage(id=uuid4(), thread_id=thread_id, author_id=owner_id, seq=seq,
                                                request_key=request, revision=revision, input_json={"message": "Test"}))
                latest = (await viewer.get(messages, params={"limit": 2})).json()
                assert latest["thread"]["last_seq"] == 5
                assert [item["seq"] for item in latest["items"]] == [3, 5]
                assert latest["prev_before_seq"] == 3
                older = (await viewer.get(messages, params={"before_seq": 3})).json()
                assert older["prev_before_seq"] is None and len(older["items"]) == 1
                item = older["items"][0]
                assert (item["seq"], item["is_latest_revision"], item["input"]) == (1, False, {"message": "Test"})
                assert item["author"]["is_self"] is False
                incremental = (await viewer.get(messages, params={"after_seq": 1, "limit": 1})).json()
                assert [item["id"] for item in incremental["items"]] == [latest["items"][0]["id"]]
                assert (await viewer.get(messages, params={"before_seq": 3, "after_seq": 1})).status_code == 422

                assert (await viewer.patch(target, json={"title": "Changed"})).json()["code"] == "forbidden"
                assert (await viewer.delete(target)).json()["code"] == "forbidden"
                assert (await foreign.delete(target)).status_code == 404
                assert (await owner.patch(target, headers={"X-CSRF-Token": "invalid"}, json={"title": "Changed"})).json()["code"] == "csrf_failed"
                assert (await owner.delete(target, headers={"X-CSRF-Token": "invalid"})).json()["code"] == "csrf_failed"
                assert (await owner.patch(target, json={"title": "   "})).status_code == 422
                renamed = await owner.patch(target, json={"title": "  Renamed  "})
                assert renamed.status_code == 200 and renamed.json()["title"] == "Renamed"
                assert (await other_device.get(target)).json()["title"] == "Renamed"
                assert (await owner.delete(target)).status_code == 204
                assert (await other_device.delete(target)).status_code == 204
                assert (await other_device.get(target)).status_code == 404
                assert (await other_device.get(messages)).status_code == 404
                listing = (await viewer.get(collection)).json()["items"]
                assert all(item["id"] != str(thread_id) for item in listing)
                assert (await owner.post(collection, headers=key, json={"kind": "copilot"})).status_code == 404
                async with mvp_database() as db:
                    assert await db.get(WorkspaceThread, thread_id) is not None
                    assert await db.scalar(select(WorkspaceMessage.id).where(
                        WorkspaceMessage.thread_id == thread_id).limit(1)) is not None

                async with mvp_database.begin() as db:
                    await db.execute(update(Membership).where(Membership.org_id == org_id, Membership.user_id == viewer_id)
                                     .values(revoked_at=func.now()))
                    await db.execute(update(WebSession).where(WebSession.user_id == owner_id).values(idle_expires_at=func.now()))
                assert (await owner.get(messages)).status_code == 401
                assert (await viewer.get(messages)).status_code == 404
                async with mvp_database.begin() as db:
                    await db.execute(update(WebSession).where(WebSession.user_id == foreign_id).values(revoked_at=func.now()))
                assert (await foreign.get(messages)).status_code == 401
            finally:
                async with mvp_database.begin() as db:
                    await db.execute(delete(Organization).where(Organization.id == org_id))
                    await db.execute(delete(User).where(User.id.in_([owner_id, viewer_id, foreign_id])))

    asyncio.run(run())
