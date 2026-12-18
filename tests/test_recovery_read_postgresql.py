"""Recovery never renews restored credentials, creates sessions or accepts writes."""
import asyncio
from contextlib import contextmanager
from datetime import timedelta

from pydantic import SecretStr
from sqlalchemy import delete, event, func, select

from app.config import settings
from app.db import get_session
from app.main import app
from app.models import User, WebSession
from app.release_barrier import BARRIER_HEADER
from app.services import web_auth
from app.web_security import SESSION
from tests.postgresql_support import mvp_database
from tests.test_web_session_http import client, configured


@contextmanager
def recovery_mode(monkeypatch, tmp_path, sessions):
    state = tmp_path / "admission"
    state.write_bytes(b"recovery\n")
    token = "offline-release-" * 3

    async def database():
        async with sessions() as db:
            @event.listens_for(db.sync_session, "after_begin")
            def read_only(_, transaction, connection):
                connection.exec_driver_sql("SET TRANSACTION READ ONLY")
            yield db

    with monkeypatch.context() as patch:
        patch.setattr(settings, "RELEASE_BARRIER_STATE_FILE", str(state))
        patch.setattr(settings, "RELEASE_BARRIER_TOKEN", SecretStr(token))
        patch.setitem(app.dependency_overrides, get_session, database)
        yield {BARRIER_HEADER: token}


def test_read_only_session_fences(mvp_database, configured, tmp_path, monkeypatch):
    async def run():
        async with mvp_database.begin() as db:
            user = User()
            db.add(user)
            await db.flush()
            grant = await web_auth.rotate_session(db, user.id, None, "telegram")
            session = await db.scalar(select(WebSession).where(WebSession.user_id == user.id))
            expiry = session.idle_expires_at

        try:
            async with client() as browser, client() as stranger:
                browser.cookies.set(SESSION, grant.secret)
                csrf = "/v2/auth/csrf"
                async def writable():
                    async with mvp_database() as db:
                        yield db

                with recovery_mode(monkeypatch, tmp_path, mvp_database) as operator:
                    with monkeypatch.context() as patch:
                        patch.setitem(app.dependency_overrides, get_session, writable)
                        assert (await browser.get(csrf)).status_code == 503
                    assert (await stranger.get(csrf, headers=operator)).status_code == 401
                    assert (await browser.get(csrf)).status_code == 200
                    for method, path in [
                        ("POST", "/v2/auth/logout"), ("PATCH", "/v2/projects/x"),
                        ("POST", "/v2/messages/x/mentor/questions"), ("DELETE", "/v2/threads/x"),
                        ("POST", "/v2/threads/x/messages"), ("POST", "/internal/delivery/v2/claim"),
                        ("POST", "/chat"), ("GET", "/v2/me/privacy/export"), ("GET", "/workflows"),
                    ]:
                        response = await browser.request(method, path, headers=operator)
                        assert response.status_code == 503 and response.headers["Retry-After"] == "30"
                    async with mvp_database.begin() as db:
                        row = await db.get(WebSession, session.id)
                        assert row.idle_expires_at == expiry and row.revoked_at is None
                        row.revoked_at = func.clock_timestamp()
                    assert (await browser.get(csrf)).status_code == 401
                    for absolute in (False, True):
                        async with mvp_database.begin() as db:
                            row = await db.get(WebSession, session.id)
                            row.revoked_at = None
                            row.created_at -= timedelta(days=2)
                            row.idle_expires_at = row.created_at + timedelta(hours=1)
                            if absolute:
                                row.absolute_expires_at = row.idle_expires_at
                        assert (await browser.get(csrf)).status_code == 401
        finally:
            async with mvp_database.begin() as db:
                await db.execute(delete(User).where(User.id == user.id))

    asyncio.run(run())
