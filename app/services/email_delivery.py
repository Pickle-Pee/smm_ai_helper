"""Server-side authentication mail adapter. Never log message data or SMTP replies."""
import smtplib
import ssl
from email.message import EmailMessage
from email.policy import SMTP
from enum import StrEnum

from app.config import settings
from app.services.email_auth import EmailDelivery
from app.services.email_identity import normalize_email

class Outcome(StrEnum):
    ACCEPTED = "accepted"
    TEMPORARY = "temporary"
    REJECTED = "rejected"
    UNKNOWN = "unknown"


def configured() -> bool:
    try:
        normalize_email(settings.WEB_EMAIL_SENDER)
    except ValueError:
        return False
    return bool(settings.WEB_EMAIL_SMTP_HOST and settings.WEB_EMAIL_SMTP_USER.get_secret_value()
                and settings.WEB_EMAIL_SMTP_PASSWORD.get_secret_value())


def _reply(code: int) -> Outcome:
    if 200 <= code < 300:
        return Outcome.ACCEPTED
    if 400 <= code < 500:
        return Outcome.TEMPORARY
    return Outcome.REJECTED


def send(delivery: EmailDelivery, *, before_data) -> Outcome | None:
    path, subject, minutes = {
        "verify": ("/verify-email", "Подтверждение почты", 30),
        "reset": ("/reset-password", "Сброс пароля", 30),
        "attach": ("/attach-email/confirm", "Добавление почты к аккаунту Telegram", 10),
    }[delivery.kind]
    url = f"{settings.WEB_APP_ORIGIN}{path}#t={delivery.token}"
    message = EmailMessage(policy=SMTP)
    message["From"] = settings.WEB_EMAIL_SENDER
    message["To"] = delivery.email
    message["Subject"] = f"Brenvio · {subject}"
    message.set_content(
        f"Одноразовая ссылка действует {minutes} минут:\n\n{url}\n\n"
        "Если вы не запрашивали это письмо, его можно проигнорировать.",
        cte="quoted-printable",
    )
    payload = message.as_bytes()
    mail = None
    data_started = False
    try:
        mail = smtplib.SMTP_SSL(
            settings.WEB_EMAIL_SMTP_HOST, settings.WEB_EMAIL_SMTP_PORT, timeout=10,
            context=ssl.create_default_context(cafile=settings.WEB_EMAIL_SMTP_CA_FILE),
        )
        mail.login(settings.WEB_EMAIL_SMTP_USER.get_secret_value(), settings.WEB_EMAIL_SMTP_PASSWORD.get_secret_value())
        outcome = _reply(mail.mail(settings.WEB_EMAIL_SENDER)[0])
        if outcome != Outcome.ACCEPTED:
            return outcome
        outcome = _reply(mail.rcpt(delivery.email)[0])
        if outcome != Outcome.ACCEPTED:
            return outcome
        if not before_data():
            return None
        data_started = True
        return _reply(mail.data(payload)[0])
    except smtplib.SMTPResponseException as exc:
        # A definitive SMTP rejection, including one after DATA, is safe to classify by code.
        return _reply(exc.smtp_code)
    except (ssl.SSLCertVerificationError, smtplib.SMTPNotSupportedError, FileNotFoundError):
        return Outcome.REJECTED
    except (smtplib.SMTPServerDisconnected, OSError):
        return Outcome.UNKNOWN if data_started else Outcome.TEMPORARY
    except smtplib.SMTPException:
        return Outcome.UNKNOWN if data_started else Outcome.REJECTED
    finally:
        if mail is not None:
            # A failed QUIT must never turn a known acceptance into a retry.
            try:
                mail.close()
            except OSError:
                pass
