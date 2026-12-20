import asyncio
import hashlib
from uuid import uuid4

import pytest
from sqlalchemy import delete, select, text

from app.auth_restore_fence import fence_restored_auth
from app.config import settings
from app.db import get_session
from app.main import app
from app.models import ExternalIdentity, Organization, Project, ProviderSpendBudget, User
from app.services import privacy_erasure, web_auth
from app.web_security import SESSION
from app.services.image_storage import opaque_owner_directory
from app.workflows.workspace_image import storage_scope
from pydantic import SecretStr
from tests.postgresql_support import mvp_database
from tests.test_web_session_http import ORIGIN, client, configured


@pytest.mark.parametrize("with_mirror", [False, True])
def test_erasure_removes_owned_account_and_reconciles_old_snapshot(
    mvp_database, configured, monkeypatch, tmp_path, with_mirror,
):
    async def database():
        async with mvp_database() as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_session, database)
    journal = tmp_path / "outside-backup"
    monkeypatch.setattr(settings, "WEB_PRIVACY_ERASURE_JOURNAL", str(journal))
    monkeypatch.setattr(settings, "WEB_PRIVACY_ERASURE_JOURNAL_KEY", SecretStr("local-privacy-journal-test-" * 2))
    monkeypatch.setattr(settings, "IMAGE_STORAGE_PATH", str(tmp_path / "images"))
    email = f"erase-{uuid4().hex}@example.test"
    socket_path = tmp_path / "mirror.sock"
    if with_mirror:
        monkeypatch.setattr(settings, "WEB_PRIVACY_ERASURE_MIRROR_SOCKET", str(socket_path))
    records = []

    async def record_erasure(reader, writer):
        try:
            record = await reader.read()
            records.append(record)
            writer.write(hashlib.sha256(record).hexdigest().encode("ascii") + b"\n")
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()


    async def run():
        async with mvp_database.begin() as db:
            owner, other = User(first_name="Personal owner"), User(first_name="Other account")
            db.add_all((owner, other))
            await db.flush()
            uid, created_at, other_id = owner.id, owner.created_at, other.id
            org_id, project_id = uuid4(), uuid4()
            db.add(Organization(id=org_id, name="Personal", kind="personal", personal_user_id=uid))
            await db.flush()
            db.add(Project(id=project_id, org_id=org_id, name="Personal project", created_by=uid))
            db.add(ExternalIdentity(user_id=uid, provider="email", subject=email, verified_at=await web_auth._now(db)))
            grant = await web_auth.rotate_session(db, uid, None, "email")
            sibling = await web_auth.rotate_session(db, uid, None, "email")
        folder = opaque_owner_directory(storage_scope({"org_id": org_id, "project_id": project_id, "owner_id": uid}))
        media = tmp_path / "images" / folder / f"{uuid4().hex}.png"
        media.parent.mkdir(parents=True)
        media.write_bytes(b"synthetic image")
        async with client() as browser:
            browser.cookies.set(SESSION, grant.secret, domain="browser.test", path="/")
            csrf = await browser.get("/v2/auth/csrf")
            assert csrf.status_code == 200
            browser.headers.update({"Origin": ORIGIN, "X-CSRF-Token": csrf.json()["csrf_token"]})
            path = "/v2/me/privacy/erase"
            assert (await browser.post(path, json={"confirm": False})).status_code == 422
            assert (await browser.post(path, json={"confirm": True})).status_code == 503
            assert (await browser.get("/v2/auth/csrf")).status_code == 200
            journal.touch(mode=0o600)
            if with_mirror:
                import fcntl

                with journal.open("rb") as held:
                    fcntl.flock(held, fcntl.LOCK_EX)
                    assert (await asyncio.wait_for(browser.post(path, json={"confirm": True}), 2)).status_code == 503
                assert (await browser.get("/v2/auth/csrf")).status_code == 200
                assert (await browser.post(path, json={"confirm": True})).status_code == 503
                assert (await browser.get("/v2/auth/csrf")).status_code == 200
                assert journal.read_bytes() == b""
                server = await asyncio.start_unix_server(record_erasure, path=socket_path)
                async with server:
                    erased = await browser.post(path, json={"confirm": True})
                assert records == [journal.read_bytes()]
            else:
                erased = await browser.post(path, json={"confirm": True})
            assert erased.status_code == 204, erased.text
            assert (await browser.get("/v2/auth/csrf")).status_code == 401
        assert not media.exists()
        assert email not in journal.read_text()
        async with mvp_database.begin() as db:
            assert await db.get(User, uid) is None
            assert await web_auth.authenticate(db, sibling.secret) is None
            assert await db.scalar(select(ExternalIdentity.id).where(ExternalIdentity.subject == email)) is None
            assert await db.get(User, other_id) is not None
            # Emulate restoring the same account identity from an earlier snapshot.
            db.add(User(id=uid, first_name="Restored personal owner", created_at=created_at))
            await db.flush()
            restored_session = await web_auth.rotate_session(db, uid, None, "email")
        media.parent.mkdir()
        media.write_bytes(b"restored independent media")
        async with mvp_database.begin() as db:
            budget = await db.get(ProviderSpendBudget, 1)
            originally_blocked = budget.blocked
            assert (await fence_restored_auth(db))["erased_restored_accounts"] == 1
            assert await web_auth.authenticate(db, restored_session.secret) is None
            assert await db.get(User, uid) is None
            assert await db.get(User, other_id) is not None
            assert not (await fence_restored_auth(db)).get("erased_restored_accounts")
            assert budget.blocked
            budget.blocked = originally_blocked
            await db.execute(delete(User).where(User.id == other_id))
        assert not media.exists()

    asyncio.run(run())


def test_restored_default_project_is_erased_before_its_organization(mvp_database, monkeypatch, tmp_path):
    journal = tmp_path / "journal"
    journal.touch(mode=0o600)
    monkeypatch.setattr(settings, "WEB_PRIVACY_ERASURE_JOURNAL", str(journal))
    monkeypatch.setattr(settings, "WEB_PRIVACY_ERASURE_JOURNAL_KEY", SecretStr("local-restore-test-" * 2))
    monkeypatch.setattr(settings, "WEB_PRIVACY_ERASURE_MIRROR_SOCKET", "")
    monkeypatch.setattr(settings, "IMAGE_STORAGE_PATH", str(tmp_path / "images"))

    async def run():
        # pg_restore can install the composite NO ACTION check before the
        # ordinary cascade. Reproduce that order, rolling back all DDL and data.
        async with mvp_database() as db:
            await db.execute(text("ALTER TABLE projects DROP CONSTRAINT projects_org_id_fkey"))
            await db.execute(text("ALTER TABLE projects ADD CONSTRAINT projects_org_id_fkey "
                                  "FOREIGN KEY (org_id) REFERENCES organizations(id) ON DELETE CASCADE"))
            owners = [User(first_name=name) for name in ("Restored", "Unrelated")]
            db.add_all(owners)
            await db.flush()
            orgs, projects = [uuid4(), uuid4()], [uuid4(), uuid4()]
            for user, org_id, project_id in zip(owners, orgs, projects, strict=True):
                db.add(Organization(id=org_id, name="Personal", kind="personal", personal_user_id=user.id))
                await db.flush()
                db.add(Project(id=project_id, org_id=org_id, name="Default", created_by=user.id,
                               default_for_user=user.id))
            await db.flush()
            privacy_erasure._journal((owners[0].id, owners[0].created_at))
            assert await privacy_erasure.reconcile_restored_accounts(db) == 1
            assert await privacy_erasure.reconcile_restored_accounts(db) == 0
            for model, ids in ((User, [user.id for user in owners]), (Organization, orgs), (Project, projects)):
                assert await db.get(model, ids[0]) is None
                assert await db.get(model, ids[1]) is not None

    asyncio.run(run())
