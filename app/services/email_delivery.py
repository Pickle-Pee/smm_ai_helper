"""Server-side authentication mail adapter. Never log message data or SMTP replies."""
import logging
import smtplib
import ssl
from email.message import EmailMessage

from app.config import settings
from app.services.email_auth import EmailDelivery
from app.services.email_identity import normalize_email

log = logging.getLogger(__name__)


def configured() -> bool:
    try:
        normalize_email(settings.WEB_EMAIL_SENDER)
    except ValueError:
        return False
    return bool(settings.WEB_EMAIL_SMTP_HOST and settings.WEB_EMAIL_SMTP_USER.get_secret_value()
                and settings.WEB_EMAIL_SMTP_PASSWORD.get_secret_value())


def send(delivery: EmailDelivery) -> None:
    path = "/verify-email" if delivery.kind == "verify" else "/reset-password"
    url = f"{settings.WEB_APP_ORIGIN}{path}#t={delivery.token}"
    message = EmailMessage()
    message["From"] = settings.WEB_EMAIL_SENDER
    message["To"] = delivery.email
    message["Subject"] = "Brenvio · Подтверждение почты" if delivery.kind == "verify" else "Brenvio · Сброс пароля"
    message.set_content(
        f"Одноразовая ссылка действует 30 минут:\n\n{url}\n\n"
        "Если вы не запрашивали это письмо, его можно проигнорировать."
    )
    try:
        with smtplib.SMTP_SSL(settings.WEB_EMAIL_SMTP_HOST, settings.WEB_EMAIL_SMTP_PORT,
                              timeout=10, context=ssl.create_default_context()) as mail:
            mail.login(settings.WEB_EMAIL_SMTP_USER.get_secret_value(), settings.WEB_EMAIL_SMTP_PASSWORD.get_secret_value())
            mail.send_message(message)
    except (OSError, smtplib.SMTPException):
        log.warning("web_email_delivery_failed")
