import asyncio
import logging

from uvicorn.logging import AccessFormatter

from app.logging import ContextFilter
from tests.test_web_session_http import ORIGIN, client, configured


def test_access_formatter_omits_raw_request_target():
    canary = "synthetic-access-secret"
    record = logging.LogRecord(
        "uvicorn.access", logging.INFO, "fixture.py", 1, '%s - "%s %s HTTP/%s" %d',
        ("192.0.2.1:1234", "POST", f"/verify/{canary}?token={canary}", "1.1", 401), None,
    )
    formatter = AccessFormatter("%(request_line)s %(status_code)s")
    assert ContextFilter().filter(record)
    message = formatter.format(record)
    assert canary not in message and "POST" in message and "401" in message


def test_authentication_audit_logs_safe_outcome_without_request_data(configured, caplog):
    canary = "synthetic-auth-audit-canary"
    caplog.set_level(logging.INFO, logger="brenvio.security")

    async def run():
        async with client() as browser:
            response = await browser.post(
                f"/v2/auth/telegram/exchange?ticket={canary}", json={"token": canary},
                headers={"Origin": ORIGIN, "Cookie": f"fixture={canary}"},
            )
            assert response.status_code == 422
            return response.headers["x-request-id"]

    request_id = asyncio.run(run())
    record, = (record for record in caplog.records if record.name == "brenvio.security")
    assert record.event == "authentication" and record.outcome == "failure"
    assert record.request_id == request_id and record.http_status == 422
    assert canary not in caplog.text
