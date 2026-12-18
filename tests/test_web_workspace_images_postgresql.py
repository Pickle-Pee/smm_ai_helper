"""Authorized image delivery through the production fixed worker lane."""
import asyncio
from datetime import timedelta
import io
import os
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

from PIL import Image
import pytest
from redis.asyncio import Redis
from sqlalchemy import delete, select

from app.config import settings
from app.db import get_session
from app.llm.provider_admission import has_synthetic_workspace_admission
from app.main import app
from app.models import Job, MarketingRun, Membership, Organization, Project, ProjectBrand, User, WorkflowDelivery
from app.services import web_auth, workspace_images
from app.services.workspace_execution import WorkspaceScope, brand_fields, synthetic_input_digest
from app.web_security import SESSION
from app.worker import MarketingWorker
from app.workflows.executors import MarketingExecutors
from app.workflows.queue import RedisWakeups
from app.workflows.service import MarketingWorkflowService, utcnow
from app.workflows.workspace_image import WORKSPACE_IMAGE
from tests.postgresql_support import mvp_database
from tests.test_recovery_read_postgresql import recovery_mode
from tests.test_web_session_http import ORIGIN, client, configured


@pytest.mark.parametrize("outcome", ["completed", "stale", "lost", "synthetic"])
def test_workspace_image_worker_and_private_delivery(mvp_database, configured, monkeypatch, tmp_path, outcome):
    url = os.getenv("REDIS_TEST_URL")
    if not url:
        pytest.skip("REDIS_TEST_URL is required")

    async def database():
        async with mvp_database() as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_session, database)
    monkeypatch.setattr(settings, "WEB_WORKSPACE_ENABLED", True)
    monkeypatch.setattr(settings, "WEB_WORKSPACE_IMAGES_ENABLED", True)
    if outcome == "synthetic":
        monkeypatch.setattr(settings, "WEB_WORKSPACE_LIVE_SYNTHETIC_STAGING", True)
    monkeypatch.setattr(settings, "IMAGE_STORAGE_PATH", str(tmp_path))
    monkeypatch.setitem(app.state._state, "copilot_api", type("ReadAdapter", (), {"reader": None})())

    async def run():
        queue = RedisWakeups(Redis.from_url(url, decode_responses=True))
        workflow = MarketingWorkflowService(mvp_database, queue=queue)
        monkeypatch.setattr(workspace_images, "workflow", workflow)
        executor = MarketingExecutors()
        png = io.BytesIO()
        Image.new("RGB", (4, 4), "blue").save(png, format="PNG")
        executor.images.brief_agent.run = AsyncMock(return_value={"mode": "simple"})
        executor.images._get_background = AsyncMock(return_value=png.getvalue())
        org, project = uuid4(), uuid4()
        try:
            await queue.client.delete(queue.key)
            async with client() as owner, client() as stranger:
                async with mvp_database.begin() as db:
                    users = [User(first_name=name) for name in ("Author", "Foreign")]
                    db.add_all(users)
                    db.add(Organization(id=org, kind="team", name="Images"))
                    await db.flush()
                    uid, other = (user.id for user in users)
                    assert users[0].telegram_id is None
                    db.add(Membership(org_id=org, user_id=uid, role="editor"))
                    db.add(Project(id=project, org_id=org, name="Images", created_by=uid))
                    await db.flush()
                    db.add(ProjectBrand(project_id=project, org_id=org, brand_name="Clinic",
                                        product_description="Scheduling software", goals=["Demand"]))
                    for browser, browser_uid in ((owner, uid), (stranger, other)):
                        grant = await web_auth.rotate_session(db, browser_uid, None, "email")
                        browser.headers["Origin"] = ORIGIN
                        browser.cookies.set(SESSION, grant.secret, domain="browser.test", path="/")
                for browser in (owner, stranger):
                    csrf = await browser.get("/v2/auth/csrf")
                    browser.headers["X-CSRF-Token"] = csrf.json()["csrf_token"]
                created = await owner.post(f"/v2/projects/{project}/threads", json={"kind": "copilot"})
                assert created.status_code == 201, created.text
                thread = created.json()["id"]
                key = "w-01939f6c-8a10-7c3e-9b1a-4d5e6f708192"
                payload = {"message": "A clinic scheduling banner", "image": {"variants": 1}, "request_key": key, "revision": 1}
                submit = f"/v2/threads/{thread}/messages"
                if outcome == "synthetic":
                    assert (await owner.post(submit, json=payload)).status_code == 403
                    async with mvp_database() as db:
                        brand = await db.get(ProjectBrand, project)
                        membership = await db.get(Membership, (org, uid))
                        scope = WorkspaceScope(
                            owner_id=uid, org_id=org, project_id=project, thread_id=UUID(thread),
                            message_id=uuid4(), request_key=key, revision=1,
                            membership_version=membership.version, brand_version=brand.version,
                        )
                        raw = {"message": payload["message"], "image": payload["image"]}
                        digest = synthetic_input_digest(scope, "submission", raw, brand=brand_fields(brand))
                    monkeypatch.setattr(settings, "WEB_WORKSPACE_STAGING_INPUT_SHA256", {digest})

                    async def render(*args, **kwargs):
                        assert has_synthetic_workspace_admission()
                        return png.getvalue()

                    executor.images._get_background.side_effect = render
                first, replay = await asyncio.gather(owner.post(submit, json=payload), owner.post(submit, json=payload))
                assert first.status_code == replay.status_code == 202, (first.text, replay.text)
                assert first.json() == replay.json()
                assert (await owner.post(submit, json={**payload, "image": {"variants": 2}})).status_code == 409
                assert (await stranger.post(submit, json=payload)).status_code == 404
                message_id = first.json()["user_message"]["id"]
                message = f"/v2/messages/{message_id}"
                assert (await owner.get(message + "/result")).status_code == 409
                job_id = await queue.wait()
                assert job_id is not None
                await queue.client.delete(queue.key)
                async with mvp_database() as db:
                    saved_run = await db.scalar(select(MarketingRun.run_id).where(
                        MarketingRun.user_id == uid, MarketingRun.workflow_type == WORKSPACE_IMAGE))
                    assert await db.scalar(select(Job.job_id).where(Job.marketing_run_id == saved_run)) == job_id
                if outcome == "stale":
                    async with mvp_database.begin() as db:
                        brand = await db.get(ProjectBrand, project)
                        brand.version += 1
                elif outcome == "lost":
                    assert await workflow.claim(job_id) is not None
                restarted = MarketingWorkflowService(mvp_database, queue=queue,
                    clock=utcnow if outcome != "lost" else lambda: utcnow() + timedelta(hours=1))
                worked = await MarketingWorker(restarted, executor).once()
                assert worked is (outcome != "lost")
                read = await owner.get(f"/v2/threads/{thread}/requests/{key}")
                assert read.status_code == 200, read.text
                assert read.json()["state"] == {"completed": "completed", "synthetic": "completed", "stale": "blocked", "lost": "ambiguous"}[outcome]
                if outcome in {"completed", "synthetic"}:
                    saved = (await owner.get(message + "/result")).json()
                    artifact_id = saved["presentation"]["payload"]["artifact_ids"][0]
                    assert saved["result_kind"] == "IMAGE" and saved["provenance"]["source_kind"] == "workflow_run"
                    assert saved["provenance"]["run_id"] == saved_run
                    asset = message + "/artifacts/" + artifact_id
                    png_response = await owner.get(asset)
                    assert png_response.status_code == 200 and png_response.content.startswith(b"\x89PNG")
                    assert png_response.headers["cache-control"] == "private, no-store"
                    with recovery_mode(monkeypatch, tmp_path, mvp_database):
                        assert (await owner.get(asset)).content == png_response.content
                        assert (await stranger.get(asset)).status_code == 404
                    assert (await stranger.get(asset)).status_code == 404
                    assert (await owner.get(message + "/artifacts/" + "a" * 32)).status_code == 404
                    assert executor.images.resolve_image_path(artifact_id, user_id=str(uid)) is None
                    assert (await owner.get(message + "/result")).json() == saved
                    assert (await owner.post(submit, json=payload)).status_code == 200
                    file_path, = tmp_path.rglob(artifact_id + ".png")
                    file_path.write_bytes(b"partial output")
                    damaged = await owner.get(asset)
                    assert damaged.status_code == 503 and damaged.json()["code"] == "result_corrupted"
                    assert damaged.headers["cache-control"] == "private, no-store"
                    file_path.unlink()
                    assert (await owner.get(asset)).status_code == 404
                    assert (await owner.get(message + "/result")).json() == saved
                    executor.images._get_background.assert_awaited_once()
                    async with mvp_database.begin() as db:
                        await db.execute(delete(Membership).where(Membership.org_id == org, Membership.user_id == uid))
                    assert (await owner.get(asset)).status_code == 404
                else:
                    executor.images.brief_agent.run.assert_not_awaited()
                    executor.images._get_background.assert_not_awaited()
                async with mvp_database() as db:
                    assert await db.scalar(select(WorkflowDelivery.job_id).where(WorkflowDelivery.job_id == job_id)) is None
        finally:
            await queue.client.delete(queue.key)
            await queue.close()
            async with mvp_database.begin() as db:
                await db.execute(delete(Organization).where(Organization.id == org))
                if "uid" in locals():
                    await db.execute(delete(MarketingRun).where(MarketingRun.user_id == uid))
                    await db.execute(delete(User).where(User.id.in_([uid, other])))

    asyncio.run(run())
