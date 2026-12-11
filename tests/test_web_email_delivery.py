import smtplib
import ssl
from email import policy
from email.parser import BytesParser
from unittest.mock import MagicMock

import pytest
from pydantic import SecretStr

from app.config import settings
from app.services import email_delivery
from app.services.email_auth import EmailDelivery


@pytest.fixture
def mailbox_settings(monkeypatch):
    for name, value in {
        "WEB_APP_ORIGIN": "https://cabinet.test",
        "WEB_EMAIL_SENDER": "sender@example.test",
        "WEB_EMAIL_SMTP_HOST": "smtp.example.test",
        "WEB_EMAIL_SMTP_PORT": 465,
        "WEB_EMAIL_SMTP_USER": SecretStr("fixture smtp user"),
        "WEB_EMAIL_SMTP_PASSWORD": SecretStr("fixture smtp password"),
    }.items():
        monkeypatch.setattr(settings, name, value)


@pytest.mark.parametrize(("kind", "path"), [
    ("verify", "/verify-email"),
    ("reset", "/reset-password"),
    ("attach", "/attach-email/confirm"),
])
def test_mail_has_the_right_fragment_and_uses_verified_tls(monkeypatch, mailbox_settings, kind, path):
    transport = MagicMock()
    connection = transport.return_value
    connection.mail.return_value = connection.rcpt.return_value = connection.data.return_value = (250, b"")
    connection.close.side_effect = smtplib.SMTPServerDisconnected("fixture close failure")
    monkeypatch.setattr(smtplib, "SMTP_SSL", transport)
    fixture_token = "A" * 43

    assert email_delivery.configured()
    assert email_delivery.send(
        EmailDelivery("recipient@example.test", fixture_token, kind), before_data=lambda: True,
    ) == email_delivery.Outcome.ACCEPTED

    assert transport.call_args.args == ("smtp.example.test", 465)
    context = transport.call_args.kwargs["context"]
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname
    message = BytesParser(policy=policy.default).parsebytes(connection.data.call_args.args[0])
    assert message["To"] == "recipient@example.test"
    assert f"https://cabinet.test{path}#t={fixture_token}" in message.get_content()


@pytest.mark.parametrize(("stage", "failure", "expected"), [
    ("connect", TimeoutError(), "temporary"),
    ("connect", ssl.SSLCertVerificationError(), "rejected"),
    ("login", smtplib.SMTPAuthenticationError(454, b"private"), "temporary"),
    ("login", smtplib.SMTPAuthenticationError(535, b"private"), "rejected"),
    ("mail", (451, b"private"), "temporary"),
    ("rcpt", (550, b"private"), "rejected"),
    ("data", smtplib.SMTPDataError(451, b"private"), "temporary"),
    ("data", (554, b"private"), "rejected"),
    ("data", smtplib.SMTPServerDisconnected("private"), "unknown"),
    ("data", TimeoutError("private"), "unknown"),
])
def test_smtp_outcomes_are_classified_by_stage(monkeypatch, mailbox_settings, caplog, stage, failure, expected):
    transport = MagicMock()
    connection = transport.return_value
    connection.mail.return_value = connection.rcpt.return_value = connection.data.return_value = (250, b"")
    failing = transport if stage == "connect" else getattr(connection, stage)
    if isinstance(failure, Exception):
        failing.side_effect = failure
    else:
        failing.return_value = failure
    monkeypatch.setattr(smtplib, "SMTP_SSL", transport)
    before_data = MagicMock(return_value=True)
    assert email_delivery.send(
        EmailDelivery("recipient@example.test", "A" * 43, "verify"), before_data=before_data,
    ) == expected
    assert before_data.called == (stage == "data")
    assert "private" not in caplog.text


def test_no_data_without_durable_fence(monkeypatch, mailbox_settings):
    transport = MagicMock()
    transport.return_value.mail.return_value = transport.return_value.rcpt.return_value = (250, b"")
    monkeypatch.setattr(smtplib, "SMTP_SSL", transport)
    assert email_delivery.send(
        EmailDelivery("recipient@example.test", "A" * 43, "verify"), before_data=lambda: False,
    ) is None
    transport.return_value.data.assert_not_called()
