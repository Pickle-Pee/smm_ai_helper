"""Browser trust boundary for /v2 only."""
import asyncio
import base64
import hashlib
import hmac
import ipaddress
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from math import ceil
from urllib.parse import urlsplit

from fastapi import Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from starlette._utils import get_route_path
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import ClientDisconnect

from app.config import settings
from app.db import get_session
from app.models import WebSession
from app.services import web_auth, web_me
from app.services.password_policy import BlockedPassword

SESSION = "__Host-brenvio_session"
ATTEMPT = "__Host-brenvio_attempt"
EMAIL_ATTEMPT = "__Host-brenvio_email_attempt"
SAFE = {"GET", "HEAD", "OPTIONS"}
CACHE_CONTROL = "private, no-store"
AUTH_BODY_MAX_BYTES = 16 * 1024
AUTH_BODY_TIMEOUT_SECONDS = 10
_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"


class WebFailure(Exception):
    def __init__(self, status: int, code: str, *, quota: tuple[str, datetime] | None = None):
        self.status = status
        self.code = code
        self.quota = quota


def error(status: int, code: str, *, quota: tuple[str, datetime] | None = None) -> JSONResponse:
    request_id = uuid.uuid4().hex
    body = {"schema_version": "web_api.v2", "kind": "ERROR", "code": code, "request_id": request_id}
    headers = {"Cache-Control": CACHE_CONTROL, "X-Request-ID": request_id}
    if quota is not None:
        scope, resets_at = quota
        retry_after = max(0, ceil((resets_at - datetime.now(timezone.utc)).total_seconds()))
        body.update(quota={"scope": scope, "window": "day", "resets_at": resets_at.isoformat()},
                    retry_after_seconds=retry_after)
        headers["Retry-After"] = str(retry_after)
    return JSONResponse(body, status_code=status, headers=headers)


def origin_key(value: str):
    # Accept a serialized HTTPS origin only. Reject URL parser normalization of
    # credentials, controls, backslashes, empty query/fragment, or a trailing path.
    if not re.fullmatch(r"https://(?:[A-Za-z0-9.-]+|\[[0-9a-fA-F:]+\])(?::[0-9]{1,5})?", value):
        return None
    try:
        parts = urlsplit(value)
        host = parts.hostname
        if ":" in host:
            host = str(ipaddress.IPv6Address(host))
        elif len(host) > 253 or not all(re.fullmatch(_LABEL, label) for label in host.split(".")):
            return None
        if parts.port == 0:
            return None
        return host, parts.port or 443
    except ValueError:
        return None


def valid_config():
    secret = settings.WEB_CSRF_SECRET.get_secret_value()
    return (origin_key(settings.WEB_APP_ORIGIN) is not None and len(secret.encode()) >= 32
            and secret != settings.BOT_BACKEND_TOKEN)


def check_origin(request: Request):
    origins = request.headers.getlist("origin")
    sites = request.headers.getlist("sec-fetch-site")
    if sites and sites != ["same-origin"]:
        raise WebFailure(403, "csrf_failed")
    if origins:
        if len(origins) == 1 and origin_key(origins[0]) == origin_key(settings.WEB_APP_ORIGIN):
            return
    elif sites == ["same-origin"]:
        return
    raise WebFailure(403, "csrf_failed")


def check_cookie_ambiguity(request: Request):
    seen = set()
    for header in request.headers.getlist("cookie"):
        for item in header.split(";"):
            name, separator, _ = item.partition("=")
            name = name.strip()
            if separator and name in (SESSION, ATTEMPT, EMAIL_ATTEMPT):
                if name in seen:
                    raise WebFailure(401, "unauthenticated" if name == SESSION else "login_token_invalid")
                seen.add(name)


def csrf(row: WebSession) -> str:
    key = settings.WEB_CSRF_SECRET.get_secret_value().encode()
    message = b"brenvio/web-csrf/v1\x00" + bytes.fromhex(row.token_hash)
    return base64.urlsafe_b64encode(hmac.digest(key, message, hashlib.sha256)).rstrip(b"=").decode("ascii")


@dataclass(frozen=True)
class WebPrincipal:
    session: WebSession

    @property
    def user_id(self) -> int:
        return self.session.user_id


async def optional_principal(request: Request, db: AsyncSession = Depends(get_session)) -> WebPrincipal | None:
    if getattr(request.state, "recovery_read", False):
        # Recovery is for a drained database with a SELECT-only login. Fail
        # closed if a writable transaction was supplied by mistake.
        if await db.scalar(text("SHOW transaction_read_only")) != "on":
            raise WebFailure(503, "temporarily_unavailable")
        db.info["recovery_read"] = True
    cookie = request.cookies.get(SESSION)
    row = await web_auth.authenticate(db, cookie) if cookie else None
    if row is None:
        return None
    request.state.security_principal_id = row.user_id
    if request.method not in SAFE:
        headers = request.headers.getlist("x-csrf-token")
        if len(headers) != 1 or not hmac.compare_digest(headers[0].encode(), csrf(row).encode()):
            raise WebFailure(403, "csrf_failed")
    return WebPrincipal(row)


async def require_web_session(principal: WebPrincipal | None = Depends(optional_principal)) -> WebPrincipal:
    if principal is None:
        raise WebFailure(401, "unauthenticated")
    return principal


def auth_body_path(path: str) -> bool:
    return path.startswith(("/v2/auth/", "/v2/account-links/"))


def bounded_auth_receive(receive):
    received = 0

    async def read():
        nonlocal received
        message = await receive()
        if message["type"] == "http.request":
            received += len(message.get("body", b""))
            if received > AUTH_BODY_MAX_BYTES:
                raise WebFailure(413, "invalid_request")
        return message

    return read


class WebBoundary(BaseHTTPMiddleware):
    async def __call__(self, scope, receive, send):
        path = get_route_path(scope) if scope["type"] == "http" else ""
        if path == "/v2" or path.startswith("/v2/"):
            if scope["method"] not in SAFE and auth_body_path(path):
                receive = bounded_auth_receive(receive)
            await super().__call__(scope, receive, send)
        else:
            await self.app(scope, receive, send)

    async def dispatch(self, request: Request, call_next):
        path = get_route_path(request.scope)
        if not settings.WEB_API_ENABLED:
            return error(404, "not_found")
        try:
            if not valid_config():
                return error(503, "temporarily_unavailable")
            if any(name in request.headers for name in ("authorization", "x-telegram-user-id", "x-bot-backend-token")):
                return error(401, "unauthenticated")
            if request.method not in SAFE:
                check_origin(request)
            check_cookie_ambiguity(request)
            if path.startswith("/v2/auth/telegram/") and not settings.WEB_TELEGRAM_LOGIN_ENABLED:
                return error(403, "feature_disabled")
            if path.startswith("/v2/auth/email/") and not settings.WEB_EMAIL_AUTH_ENABLED:
                return error(403, "feature_disabled")
            if path.startswith("/v2/auth/email/attachment/") and not (
                settings.WEB_ACCOUNT_LINKING_ENABLED and settings.WEB_TELEGRAM_LOGIN_ENABLED
                and settings.WEB_EMAIL_ATTACHMENT_ENABLED
            ):
                return error(403, "feature_disabled")
            documents_route = (path.startswith("/v2/documents/") or
                               re.fullmatch(r"/v2/projects/[^/]+/documents", path))
            if documents_route and not settings.WEB_DOCUMENTS_ENABLED:
                return error(404, "not_found") if request.method in SAFE else error(403, "feature_disabled")
            workspace_route = (path.startswith(("/v2/threads/", "/v2/messages/")) or
                               re.fullmatch(r"/v2/projects/[^/]+/threads", path))
            if workspace_route and not settings.WEB_WORKSPACE_ENABLED:
                return error(404, "not_found") if request.method in SAFE else error(403, "feature_disabled")
            link_route = path.startswith(("/v2/account-links/", "/v2/me/telegram-history", "/v2/me/telegram-brand"))
            if link_route and not (settings.WEB_EMAIL_AUTH_ENABLED and settings.WEB_ACCOUNT_LINKING_ENABLED):
                return error(403, "feature_disabled")
            if request.method not in SAFE and auth_body_path(path):
                lengths = request.headers.getlist("content-length")
                if lengths:
                    length = lengths[0]
                    if len(lengths) != 1 or not length.isascii() or not length.isdecimal():
                        return error(400, "invalid_request")
                    if len(length) > 20 or int(length) > AUTH_BODY_MAX_BYTES:
                        return error(413, "invalid_request")
                # Cache only the bounded body, then let the router parse it normally.
                try:
                    async with asyncio.timeout(AUTH_BODY_TIMEOUT_SECONDS):
                        await request.body()
                except ClientDisconnect:
                    return error(400, "invalid_request")
                except TimeoutError:
                    return error(408, "invalid_request")
            response = await call_next(request)
            # FastAPI validation details can contain the raw rejected input. Never
            # forward those or slash redirects (Location would repeat the query).
            if response.status_code == 422:
                return error(422, "invalid_request")
            if response.status_code in (307, 404):
                return error(404, "not_found")
            if response.status_code == 405:
                return error(405, "invalid_request")
        except WebFailure as exc:
            return error(exc.status, exc.code, quota=exc.quota)
        except web_auth.InvalidLogin:
            return error(401, "login_token_invalid")
        except BlockedPassword:
            return error(422, "weak_password")
        except web_me.OnboardingUnavailable:
            return error(503, "temporarily_unavailable")
        except Exception:
            # Driver, commit and serialization errors can carry sensitive values.
            return error(503, "temporarily_unavailable")
        response.headers["Cache-Control"] = CACHE_CONTROL
        return response
