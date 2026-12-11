"""Emit request security events from server-owned names and numeric outcomes."""
import logging
import re

from starlette._utils import get_route_path

log = logging.getLogger("brenvio.security")
_ACTIONS = {
    ("POST", "/v2/auth/email/login"): "authentication",
    ("POST", "/v2/auth/email/verify"): "email_verification",
    ("POST", "/v2/auth/telegram/exchange"): "authentication",
    ("POST", "/v2/auth/email/change-password"): "password_change",
    ("POST", "/v2/auth/email/reset-password"): "password_reset",
    ("POST", "/v2/auth/logout"): "session_revocation",
    ("POST", "/v2/auth/sessions/revoke-others"): "session_revocation",
    ("POST", "/v2/auth/sessions/revoke-all"): "session_revocation",
    ("POST", "/v2/account-links/confirm"): "identity_link",
    ("POST", "/v2/account-links/unlink"): "identity_unlink",
    ("POST", "/v2/auth/email/attachment/confirm"): "identity_link",
    ("POST", "/v2/auth/email/attachment/unlink"): "identity_unlink",
    ("GET", "/v2/me/privacy/export"): "personal_data_export",
    ("POST", "/v2/me/privacy/erase"): "account_erasure",
}


class SecurityAudit:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = get_route_path(scope)
        action = _ACTIONS.get((scope["method"], path))
        if scope["method"] == "DELETE" and re.fullmatch(r"/v2/auth/sessions/[0-9]{1,19}", path):
            action = "session_revocation"

        async def audit_send(message):
            if message["type"] == "http.response.start":
                status = message["status"]
                event = action
                if status == 429:
                    event = "rate_limited"
                elif not event and status in (401, 403, 404) and path.startswith(("/v2/", "/internal/")):
                    event = "access_denied"
                if event is not None:
                    state = scope.get("state", {})
                    principal = state.get("security_principal_id", "-")
                    headers = dict(message.get("headers", ()))
                    request_id = headers.get(b"x-request-id", b"")
                    correlation = request_id.decode("ascii") if re.fullmatch(rb"[0-9a-f]{32}", request_id) else "-"
                    outcome = "success" if status < 400 else "failure"
                    log.info(
                        "security_event event=%s outcome=%s http_status=%d", event, outcome, status,
                        extra={"event": event, "outcome": outcome, "http_status": status,
                               "request_id": correlation, "user_id": principal},
                    )
            await send(message)

        await self.app(scope, receive, audit_send)
