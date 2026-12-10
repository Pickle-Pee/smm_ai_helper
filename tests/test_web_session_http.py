"""ASGI client, no network. Public schema snapshot from web db1135fc (see B2.2 notes)."""
import asyncio
import hashlib
import hmac
import base64
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from jsonschema import Draft202012Validator, FormatChecker
from pydantic import SecretStr
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from app import web_security, web_session_dto as dto
from app.config import settings
from app.db import get_session
from app.main import app
from app.web_security import csrf, origin_key, require_web_session
from app.models import WebSession

ORIGIN = "https://browser.test"
FIXTURES = Path(__file__).parent / "fixtures/web_sessions"
SCHEMAS = json.loads((FIXTURES / "openapi-schemas.json").read_text(encoding="utf8"))
EXAMPLE = json.loads((FIXTURES / "auth-exchange.200.json").read_text(encoding="utf8"))


def validate(name, value):
    schema = {**SCHEMAS, "$ref": "#/components/schemas/" + name}
    Draft202012Validator(schema, format_checker=FormatChecker()).validate(value)


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setattr(settings, "WEB_API_ENABLED", True)
    monkeypatch.setattr(settings, "WEB_TELEGRAM_LOGIN_ENABLED", True)
    monkeypatch.setattr(settings, "WEB_APP_ORIGIN", ORIGIN)
    monkeypatch.setattr(settings, "WEB_CSRF_SECRET", SecretStr("test-server-key-" * 3))


def client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN)


def test_invalid_json_types_and_boundaries_have_safe_errors(configured, monkeypatch):
    for flag in ("WEB_EMAIL_AUTH_ENABLED", "WEB_DOCUMENTS_ENABLED", "WEB_WORKSPACE_ENABLED"):
        monkeypatch.setattr(settings, flag, True)
    db = Mock(spec_set=AsyncSession)

    async def get_test_session():
        yield db

    async def test_principal():
        return SimpleNamespace(user_id=1)

    monkeypatch.setitem(app.dependency_overrides, get_session, get_test_session)
    monkeypatch.setitem(app.dependency_overrides, require_web_session, test_principal)

    resource_id = "00000000-0000-4000-8000-000000000001"
    email_path = "/v2/auth/email/login"
    project_path = f"/v2/orgs/{resource_id}/projects"
    document_path = f"/v2/documents/{resource_id}"
    messages_path = f"/v2/threads/{resource_id}/messages"
    sample = "synthetic private input for validation"
    invalid_strings = (None, False, 7, 0.5, [sample], {"value": sample})
    message = {"message": sample, "request_key": "w-00000000-0000-7000-8000-000000000001", "revision": 1}

    cases = [("POST", email_path, value) for value in (None, False, 7, 0.5, sample, [sample])]
    cases.extend(("POST", email_path, {"email": "fixture@example.test", "password": value})
                 for value in (*invalid_strings, sample * 8))
    cases.extend(("POST", project_path, {"name": value}) for value in (*invalid_strings, sample * 4))
    cases.append(("POST", project_path, {"name": sample, "brand": {"goals": [sample] * 11}}))
    cases.extend(("PUT", document_path, {"title": sample, "markdown": sample, "expected_version": value})
                 for value in (None, False, 0, 1.5, "1", 2**53))
    cases.extend(("POST", messages_path, {**message, "image": {"variants": value}})
                 for value in (None, False, 0, 1.5, "1", 4))
    cases.append(("POST", messages_path, {**message, "context": {"unexpected": sample}}))

    async def run():
        async with client() as browser:
            browser.headers.update({"Origin": ORIGIN, "Content-Type": "application/json"})
            for case, (method, path, body) in enumerate(cases):
                response = await browser.request(method, path, content=json.dumps(body))
                assert response.status_code == 422, (case, method, path)
                data = response.json()
                assert data == {"schema_version": "web_api.v2", "kind": "ERROR", "code": "invalid_request",
                                "request_id": response.headers["X-Request-ID"]}
                assert response.headers["Cache-Control"] == "private, no-store"
                assert sample not in response.text

    asyncio.run(run())
    assert not db.mock_calls


def test_approved_dtos(configured):
    result = dto.AuthSession.model_validate(EXAMPLE).model_dump(mode="json")
    validate("AuthSession", result)
    validate("Me", result["me"])
    row = WebSession(token_hash=hashlib.sha256(b"cookie").hexdigest())
    expected = hmac.digest(("test-server-key-" * 3).encode(),
                           b"brenvio/web-csrf/v1\x00" + bytes.fromhex(row.token_hash), "sha256")
    assert csrf(row) == base64.urlsafe_b64encode(expected).rstrip(b"=").decode()


@pytest.mark.parametrize("origin", ["", "http://host", "https://host/", "https://u:p@host",
                                    "https://*.test", "https://host?", "https://host#",
                                    "https://host:65536", "https://host\\foo", "https://host\n"])
def test_invalid_configuration_origins(origin):
    assert origin_key(origin) is None


@pytest.mark.parametrize("origin,site,ok", [
    (ORIGIN, None, True), (ORIGIN + ":443", "same-origin", True), (None, "same-origin", True),
    (ORIGIN, "cross-site", False), ("https://bad.test", "same-origin", False),
    (None, None, False), ("null", None, False), (None, "same-site", False), (ORIGIN + ":8443", None, False),
])
def test_origin_matrix(configured, origin, site, ok):
    async def run():
        headers = {}
        if origin is not None:
            headers["Origin"] = origin
        if site:
            headers["Sec-Fetch-Site"] = site
        async with client() as browser:
            response = await browser.post("/v2/auth/logout", headers=headers)
            assert response.status_code == (204 if ok else 403)
            assert response.headers["Cache-Control"] == "private, no-store"
            if not ok:
                validate("ErrorResponse", response.json())
                assert "Set-Cookie" not in response.headers
    asyncio.run(run())


@pytest.mark.parametrize("api,login", [(False, False), (False, True), (True, False), (True, True)])
def test_flags(configured, monkeypatch, api, login):
    monkeypatch.setattr(settings, "WEB_API_ENABLED", api)
    monkeypatch.setattr(settings, "WEB_TELEGRAM_LOGIN_ENABLED", login)

    async def run():
        async with client() as browser:
            for path in ["challenge", "exchange"]:
                r = await browser.post("/v2/auth/telegram/" + path, headers={"Origin": ORIGIN},
                                       json={"token": "validation-secret"})
                assert r.status_code == (404 if not api else 422 if login else 403)
                assert "validation-secret" not in r.text
                assert r.headers["cache-control"] == "private, no-store"
            for path in ("/v2/auth/csrf", "/v2/me"):
                assert (await browser.get(path)).status_code == (401 if api else 404)
            response = await browser.post("/v2/auth/logout", headers={"Origin": ORIGIN})
            assert response.status_code == (204 if api else 404)
    asyncio.run(run())


def test_closed_config_bot_credentials_and_db_error(configured, monkeypatch, caplog):
    marker = "never-echo-this-secret"
    async def unavailable_db():
        raise OperationalError("query", {"secret": marker}, RuntimeError(marker))

    monkeypatch.setitem(app.dependency_overrides, get_session, unavailable_db)

    async def run():
        async with client() as browser:
            browser.cookies.set("__Host-brenvio_session", marker)
            for headers in ({"Authorization": "Bearer " + marker}, {"X-Telegram-User-ID": "12"}):
                r = await browser.get("/v2/me", headers=headers)
                assert r.status_code == 401
            for path in ("/v2/me", "/v2/auth/csrf", "/v2/auth/logout"):
                r = await browser.request("POST" if path.endswith("logout") else "GET", path, headers={"Origin": ORIGIN})
                assert r.status_code == 503
                validate("ErrorResponse", r.json())
                assert r.headers["x-request-id"] == r.json()["request_id"]
                assert marker not in r.text and "set-cookie" not in r.headers
                assert r.headers["cache-control"] == "private, no-store"
            monkeypatch.setattr(settings, "WEB_APP_ORIGIN", "http://invalid")
            assert (await browser.post("/v2/auth/logout", headers={"Origin": ORIGIN})).status_code == 503
        assert marker not in caplog.text
    asyncio.run(run())


def test_root_path_preserves_feature_and_origin_guards(configured, monkeypatch):
    async def run():
        transport = httpx.ASGITransport(app=app, root_path="/api")
        async with httpx.AsyncClient(transport=transport, base_url=ORIGIN + "/api/") as browser:
            monkeypatch.setattr(settings, "WEB_API_ENABLED", False)
            r = await browser.post("v2/auth/logout")
            assert r.status_code == 404 and r.headers["cache-control"] == "private, no-store"
            monkeypatch.setattr(settings, "WEB_API_ENABLED", True)
            assert (await browser.post("v2/auth/logout")).status_code == 403
            monkeypatch.setattr(settings, "WEB_TELEGRAM_LOGIN_ENABLED", False)
            r = await browser.post("v2/auth/telegram/challenge", headers={"Origin": ORIGIN})
            assert r.status_code == 403 and r.json()["code"] == "feature_disabled"
    asyncio.run(run())


@pytest.mark.parametrize("body_kind, status", [("declared", 413), ("stream", 413), ("slow", 408)])
def test_auth_body_budget_applies_before_request_dependencies(configured, monkeypatch, body_kind, status):
    marker = b"private synthetic body"
    monkeypatch.setattr(web_security, "AUTH_BODY_MAX_BYTES", len(marker))
    monkeypatch.setattr(web_security, "AUTH_BODY_TIMEOUT_SECONDS", 0.02)
    dependency_entered = False

    async def session():
        nonlocal dependency_entered
        dependency_entered = True
        raise AssertionError("Oversized or incomplete request reached the router")

    async def chunks():
        yield marker
        if body_kind == "slow":
            await asyncio.sleep(10)
        yield b"x"

    monkeypatch.setitem(app.dependency_overrides, get_session, session)

    async def run():
        content = marker + b"x" if body_kind == "declared" else chunks()
        async with client() as browser:
            response = await browser.post("/v2/auth/telegram/exchange", headers={"Origin": ORIGIN}, content=content)
            assert response.status_code == status
            assert response.json()["code"] == "invalid_request"
            assert response.headers["cache-control"] == "private, no-store"
            assert marker not in response.content

    asyncio.run(run())
    assert not dependency_entered


def test_http_success_schemas_and_required_fields():
    public = app.openapi()
    for path, method, model in [
        ("/v2/auth/telegram/challenge", "post", "TelegramBrowserChallenge"),
        ("/v2/auth/telegram/exchange", "post", "AuthSession"),
        ("/v2/auth/csrf", "get", "CsrfToken"),
        ("/v2/me", "get", "Me"),
    ]:
        response = public["paths"][path][method]["responses"]["200"]
        ref = response["content"]["application/json"]["schema"]["$ref"]
        assert ref.endswith("/" + model)
        actual = public["components"]["schemas"][model]
        approved = SCHEMAS["components"]["schemas"][model]
        assert set(actual["properties"]) == set(approved["properties"])
        assert set(actual["required"]) == set(approved["required"])
