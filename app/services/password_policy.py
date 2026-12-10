"""Local policy for single-factor email passwords."""

import hashlib
import unicodedata
from pathlib import Path

MIN_PASSWORD_LENGTH = 15
MAX_PASSWORD_LENGTH = 256
_BLOCKLIST = frozenset(
    Path(__file__).with_name("common_passwords.sha256").read_text(encoding="ascii").splitlines()
)
if len(_BLOCKLIST) < 3000:
    raise RuntimeError("The password blocklist is incomplete")


class BlockedPassword(ValueError):
    """A common or compromised password cannot be set."""


def validate_password_input(password: str) -> str:
    if not 1 <= len(password) <= MAX_PASSWORD_LENGTH:
        raise ValueError("Invalid password length")
    try:
        password.encode("utf-8")
    except UnicodeError:
        raise ValueError("Invalid password text") from None
    return password


def normalize_new_password(password: str) -> str:
    normalized = unicodedata.normalize("NFC", validate_password_input(password))
    if not MIN_PASSWORD_LENGTH <= len(normalized) <= MAX_PASSWORD_LENGTH:
        raise ValueError("Invalid new password length")
    return normalized


def require_allowed_password(password: str) -> str:
    normalized = normalize_new_password(password)
    digest = hashlib.sha256(normalized.casefold().encode("utf-8")).hexdigest()
    if digest in _BLOCKLIST:
        raise BlockedPassword()
    return normalized
