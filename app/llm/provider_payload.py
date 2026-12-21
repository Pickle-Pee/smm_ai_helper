"""Screen provider request bodies for configured service credentials."""
import json
from urllib.parse import unquote, urlsplit

from pydantic import SecretStr

from app.config import settings


class ProviderPayloadRejected(RuntimeError):
    """A provider request contains sensitive configuration."""


def reject_service_credentials(payload: dict) -> None:
    credentials = {
        settings.TELEGRAM_BOT_TOKEN, settings.BOT_BACKEND_TOKEN, settings.OPENAI_API_KEY,
        *(value.get_secret_value() for value in vars(settings).values() if isinstance(value, SecretStr)),
    }
    # A rotated keyring is a single SecretStr, but each reader key is
    # individually sensitive even while checkpoint admissions are disabled.
    try:
        ring = json.loads(settings.GRAPH_CHECKPOINT_KEYS.get_secret_value() or "{}")
    except (ValueError, RecursionError):
        ring = {}
    if isinstance(ring, dict):
        credentials.update(key for key in ring.values() if isinstance(key, str))
    for url in (settings.DATABASE_URL, settings.REDIS_URL):
        try:
            password = urlsplit(url).password
        except ValueError:
            continue
        if password:
            credentials.update((password, unquote(password)))
    # Short configuration values can be ordinary words. Production credentials
    # have a separate strength requirement.
    credentials = {value for value in credentials if len(value) >= 16}
    pending = [payload]
    while pending:
        value = pending.pop()
        if isinstance(value, dict):
            pending.extend(value)
            pending.extend(value.values())
        elif isinstance(value, (list, tuple)):
            pending.extend(value)
        elif isinstance(value, str) and any(secret in value for secret in credentials):
            raise ProviderPayloadRejected("Provider request contains sensitive configuration")
