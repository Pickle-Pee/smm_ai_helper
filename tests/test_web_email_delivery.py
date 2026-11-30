import smtplib
import ssl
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
    monkeypatch.setattr(smtplib, "SMTP_SSL", transport)
    fixture_token = "A" * 43

    assert email_delivery.configured()
    email_delivery.send(EmailDelivery("recipient@example.test", fixture_token, kind))

    assert transport.call_args.args == ("smtp.example.test", 465)
    context = transport.call_args.kwargs["context"]
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname
    connection = transport.return_value.__enter__.return_value
    message = connection.send_message.call_args.args[0]
    assert message["To"] == "recipient@example.test"
    assert f"https://cabinet.test{path}#t={fixture_token}" in message.get_content()


def test_provider_failure_logs_only_the_event(monkeypatch, mailbox_settings, caplog):
    private_response = "mailbox details from a fixture provider reply"
    monkeypatch.setattr(smtplib, "SMTP_SSL", MagicMock(side_effect=smtplib.SMTPException(private_response)))
    email_delivery.send(EmailDelivery("recipient@example.test", "A" * 43, "verify"))
    assert "web_email_delivery_failed" in caplog.text
    assert private_response not in caplog.text
    assert "recipient@example.test" not in caplog.text
