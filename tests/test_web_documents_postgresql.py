"""Authenticated document CRUD and concurrency on disposable PostgreSQL."""
import asyncio
import os
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config

from app.config import settings
from app.db import get_session
from app.main import app
from app.models import WorkspaceMessage, WorkspaceResultSnapshot, WorkspaceThread
from app.services import web_auth, workspace_results
from tests.postgresql_support import mvp_database
from tests.test_recovery_read_postgresql import recovery_mode
from tests.test_web_auth_postgresql import actors, call
from tests.test_web_session_http import ORIGIN, client, configured


async def login(browser, factory, actor):
    browser.headers["Origin"] = ORIGIN
    token = {"token": (await call(factory, web_auth.issue, actor)).secret}
    challenge = await browser.post("/v2/auth/telegram/challenge", json=token)
    await call(factory, web_auth.confirm, actor, challenge.json()["confirmation_code"])
    response = await browser.post("/v2/auth/telegram/exchange", json=token)
    assert response.status_code == 200
    browser.headers["X-CSRF-Token"] = response.json()["csrf_token"]
    return response.json()["me"]


async def seed_result(factory, project, org, uid):
    thread_id, request_id, result_id = uuid4(), uuid4(), uuid4()
    payload = {"schema_version": "web_chat.v1", "kind": "CHAT_REPLY", "reply": "Сохранённый ответ для импорта", "follow_up_question": None}
    async with factory.begin() as db:
        db.add(WorkspaceThread(id=thread_id, project_id=project, org_id=org, created_by=uid, kind="copilot"))
        await db.flush()
        db.add(WorkspaceMessage(id=request_id, thread_id=thread_id, author_id=uid, seq=1,
                                request_key=f"w-{uuid4()}", revision=1, input_json={}))
        await db.flush()
        db.add(WorkspaceResultSnapshot(id=uuid4(), assistant_id=result_id, request_id=request_id, thread_id=thread_id,
                                       seq=2, state="completed", kind="CHAT_REPLY", schema_version="web_chat.v1",
                                       writer_version="test", payload_hash=workspace_results.canonical_hash(payload),
                                       payload=payload))
    return str(result_id), workspace_results.canonical_hash(payload)


def test_documents_versioned_lifecycle_and_boundaries(mvp_database, actors, configured, monkeypatch, tmp_path):
    async def database():
        async with mvp_database() as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_session, database)
    monkeypatch.setattr(settings, "WEB_DOCUMENTS_ENABLED", True)
    monkeypatch.setattr(settings, "DATABASE_URL", os.environ["MVP_TEST_DATABASE_URL"])

    async def run():
        async with client() as owner, client() as stranger:
            me = await login(owner, mvp_database, actors[0])
            assert me["features"]["documents"]
            assert not me["features"]["web_chat"]
            with monkeypatch.context() as guarded:
                guarded.setattr(settings, "WEB_WORKSPACE_ENABLED", True)
                guarded.setattr(settings, "WEB_WORKSPACE_SYNTHETIC_CONVERSATION_ENABLED", True)
                guarded.setattr(settings, "DATABASE_URL", "postgresql+asyncpg://localhost/smm_mvp_test_w2_capability")
                guarded.setattr(settings, "OPENAI_BASE_URL", "http://127.0.0.1:8090/v1")
                guarded.setattr(settings, "OPENAI_API_KEY", "w2-synthetic-offline")
                assert (await owner.get("/v2/me")).json()["features"]["web_chat"]
            foreign = await login(stranger, mvp_database, actors[1])
            org, alien_org = [item["memberships"][0]["organization"]["id"] for item in (me, foreign)]
            project = (await owner.get(f"/v2/orgs/{org}/projects")).json()["items"][0]["id"]
            alien_project = (await stranger.get(f"/v2/orgs/{alien_org}/projects")).json()["items"][0]["id"]
            listing = f"/v2/projects/{project}/documents"
            body = {"title": "План 100%", "markdown": "# Охват\n\n- Пример"}
            key = {"Idempotency-Key": str(uuid4())}
            replies = await asyncio.gather(*(owner.post(listing, json=body, headers=key) for _ in range(2)))
            assert sorted(reply.status_code for reply in replies) == [200, 201], [r.text for r in replies]
            original = replies[0].json()
            assert original == replies[1].json()
            assert original["version"] == 1
            url = "/v2/documents/" + original["id"]
            with recovery_mode(monkeypatch, tmp_path, mvp_database):
                assert (await owner.get(listing)).json()["items"][0]["can_edit"] is False
                assert (await owner.get(url)).json() == {**original, "can_edit": False}
                assert (await owner.get(url + "/versions/1")).json()["markdown"] == body["markdown"]
                assert (await stranger.get(url)).status_code == 404
                assert (await owner.delete(url, params={"expected_version": 1})).status_code == 503
            assert (await stranger.get(listing)).status_code == 404
            assert (await stranger.get(url)).status_code == 404
            assert (await stranger.get(url + "/versions/1")).status_code == 404
            assert (await stranger.get(url + "/export")).status_code == 404
            assert (await stranger.put(url, json=dict(body, expected_version=1))).status_code == 404
            assert (await stranger.delete(url, params={"expected_version": 1})).status_code == 404
            assert (await owner.post(listing, json=dict(body, title="Другой"), headers=key)).status_code == 409
            assert (await owner.get(listing, params={"title": "план 100%"})).json()["items"][0]["id"] == original["id"]
            assert (await owner.get(listing, params={"title": "%н"})).json()["items"] == []
            edited = dict(body, title="Новый план", markdown="**Новый текст**", expected_version=1)
            replies = await asyncio.gather(*(owner.put(url, json=edited) for _ in range(2)))
            assert sorted(reply.status_code for reply in replies) == [200, 409]
            assert (await owner.get(url)).json()["markdown"] == edited["markdown"]
            bad = dict(edited, expected_version=2, markdown="bad\x00")
            assert (await owner.put(url, json=bad)).status_code == 422
            revision = (await owner.get(url + "/versions", params={"limit": 1})).json()
            assert revision["items"][0]["version"] == revision["next_before"] == 2
            assert (await owner.get(url + "/versions", params={"before": 2})).json()["items"][0]["version"] == 1
            assert (await owner.get(url + "/versions/1")).json()["markdown"] == body["markdown"]
            restored = await owner.post(url + "/versions/1/restore", json={"expected_version": 2})
            assert restored.json()["version"] == 3 and restored.json()["title"] == body["title"]
            assert (await owner.get(url + "/versions/3")).json()["restored_from"] == 1
            with patch("logging.config.fileConfig"), pytest.raises(RuntimeError, match="cannot discard saved project documents"):
                await asyncio.to_thread(command.downgrade, Config("alembic.ini"), "20261208_0030")
            assert (await owner.get(url)).json()["version"] == 3
            export = await owner.get(url + "/export")
            assert export.text == body["markdown"] and export.headers["content-disposition"].startswith("attachment;")
            assert export.headers["cache-control"] == "private, no-store"
            personal_export = "/v2/me/privacy/export"
            exported = await owner.get(personal_export, params={"section": "documents"})
            assert exported.status_code == 200 and exported.headers["cache-control"] == "private, no-store"
            assert exported.headers["content-disposition"] == 'attachment; filename="brenvio-documents.json"'
            assert [item["id"] for item in exported.json()["items"]] == [original["id"]]
            assert exported.json()["items"][0]["markdown"] == body["markdown"]
            alien_export = await stranger.get(personal_export, params={"section": "documents"})
            assert alien_export.status_code == 200 and alien_export.json()["items"] == []
            profile = (await owner.get(personal_export)).json()["items"][0]
            assert set(profile) == {"first_name", "last_name", "created_at", "identities"}
            assert (await owner.get(personal_export, params={"section": "history"})).json()["items"] == []
            for format, magic in (("docx", b"PK"), ("pdf", b"%PDF-")):
                download = await owner.get(url + "/export", params={"format": format})
                assert download.status_code == 200 and download.content.startswith(magic), download.text[:100]
                assert download.headers["content-disposition"].endswith(f'.{format}"')
                assert (await stranger.get(url + "/export", params={"format": format})).status_code == 404
            assert (await owner.delete(url, params={"expected_version": 2})).status_code == 409
            for _ in range(2):
                assert (await owner.delete(url, params={"expected_version": 3})).status_code == 204
            assert (await owner.get(url)).status_code == 404
            assert (await owner.post(listing, json=body, headers=key)).status_code == 404

            result, digest = await seed_result(mvp_database, UUID(project), UUID(org), me["user"]["id"])
            source_body = dict(body, source_result_id=result)
            different_key = {"Idempotency-Key": str(uuid4())}
            assert (await stranger.post(f"/v2/projects/{alien_project}/documents", json=source_body,
                                        headers=different_key)).status_code == 404
            imported = await owner.post(listing, json=source_body, headers=different_key)
            assert imported.status_code == 201, imported.text
            assert imported.json()["source_payload_sha256"] == digest
            assert imported.json()["source_result_id"] == result

    asyncio.run(run())


def test_document_surface_defaults_to_closed(configured):
    async def run():
        async with client() as browser:
            path = f"/v2/projects/{uuid4()}/documents"
            assert (await browser.get(path)).status_code == 404
            assert (await browser.post(path, headers={"Origin": ORIGIN}, json={})).status_code == 403
    asyncio.run(run())
