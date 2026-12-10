"""Email proof and credential transactions. Secrets are released only after commit."""
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from functools import partial
from hmac import compare_digest
from secrets import token_urlsafe
from unicodedata import normalize

import anyio
from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError
from sqlalchemy import func, select, update

from app.models import EmailAuthProof, EmailCredential, ExternalIdentity, User, WebSession
from app.services import project_onboarding, web_auth
from app.services.password_policy import MAX_PASSWORD_LENGTH, require_allowed_password, validate_password_input

TTL = timedelta(minutes=30)
_hasher = PasswordHasher(time_cost=3, memory_cost=65_536, parallelism=2, hash_len=32, salt_len=16, type=Type.ID)
_cpu_budget = anyio.CapacityLimiter(2)
# Public fixture with current production work factors, used only to equalize absent-login cost.
DUMMY_HASH = "$argon2id$v=19$m=65536,t=3,p=2$B2WIKKVp+ILYipB5ebbJdg$6Zm9EfWvtOfoskNC3t1I87Po0msHuJDGT4BnD3PJQyE"


class InvalidEmailProof(ValueError):
    pass


class InvalidPassword(ValueError):
    pass


@dataclass(frozen=True)
class EmailDelivery:
    email: str = field(repr=False)
    token: str = field(repr=False)
    kind: str
    deliverable: bool = True


def _check_password(stored: str | None, password: str) -> tuple[bool, str | None]:
    # Legacy credentials were hashed as entered. Verify both forms for non-NFC
    # input, including absent credentials, and rehash the form that matched.
    normalized = normalize("NFC", password)
    candidates = (password,)
    if normalized != password and len(normalized) <= MAX_PASSWORD_LENGTH:
        candidates += (normalized,)
    matched = None
    for candidate in candidates:
        try:
            if _hasher.verify(stored or DUMMY_HASH, candidate):
                matched = candidate
        except (InvalidHashError, VerificationError):
            continue
    if not stored or matched is None:
        return False, None
    return True, _hasher.hash(matched) if _hasher.check_needs_rehash(stored) else None


async def hash_password(password: str) -> str:
    password = require_allowed_password(password)
    return await anyio.to_thread.run_sync(_hasher.hash, password, limiter=_cpu_budget)


async def check_password(stored: str | None, password: str) -> tuple[bool, str | None]:
    try:
        validate_password_input(password)
    except ValueError:
        return False, None
    return await anyio.to_thread.run_sync(partial(_check_password, stored, password), limiter=_cpu_budget)


async def _now(db) -> datetime:
    return await db.scalar(select(func.clock_timestamp()))


async def _identity(db, email):
    return await db.scalar(select(ExternalIdentity).where(ExternalIdentity.provider == "email", ExternalIdentity.subject == email))


async def _serialize_address(db, email):
    # Keep email verification, login and password changes in the same lock order.
    await db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(email, 15742))))


async def _make_proof(db, kind, email, *, browser=None, display_name=None, credential_at=None,
                      telegram_session_id=None, ttl=TTL, deliverable=True):
    secret = token_urlsafe(32)
    now = await _now(db)
    db.add(EmailAuthProof(
        token_hash=web_auth._hash(secret), kind=kind, email=email, created_at=now, expires_at=now + ttl,
        browser_hash=web_auth._hash(browser) if browser else None,
        display_name=display_name, credential_at=credential_at, telegram_session_id=telegram_session_id,
    ))
    return EmailDelivery(email, secret, kind, deliverable)


async def start_registration(db, email, name, browser):
    # Both existing and new addresses follow the same public response and proof-write path.
    return await _make_proof(db, "verify", email, browser=browser, display_name=name,
                             deliverable=await _identity(db, email) is None)


async def supersede_registration(db, email, browser):
    now = await _now(db)
    await db.execute(update(EmailAuthProof).where(
        EmailAuthProof.email == email, EmailAuthProof.kind == "verify",
        EmailAuthProof.browser_hash == web_auth._hash(browser), EmailAuthProof.consumed_at.is_(None),
        EmailAuthProof.expires_at > now,
    ).values(consumed_at=now))


async def start_reset(db, email):
    credential = await db.get(EmailCredential, email)
    version = credential.password_changed_at if credential else datetime(1970, 1, 1, tzinfo=timezone.utc)
    return await _make_proof(db, "reset", email, credential_at=version, deliverable=credential is not None)


async def _live_proof(db, secret, kind):
    key = web_auth._hash(secret)
    email = await db.scalar(select(EmailAuthProof.email).where(EmailAuthProof.token_hash == key, EmailAuthProof.kind == kind))
    if email is None:
        raise InvalidEmailProof()
    await _serialize_address(db, email)
    proof = await db.scalar(select(EmailAuthProof).where(
        EmailAuthProof.token_hash == key, EmailAuthProof.kind == kind,
    ).with_for_update().execution_options(populate_existing=True))
    if proof is None or proof.consumed_at is not None or proof.expires_at <= await _now(db):
        raise InvalidEmailProof()
    return proof


async def register(db, token, browser, password, previous):
    proof = await _live_proof(db, token, "verify")
    if not browser or not compare_digest(proof.browser_hash, web_auth._hash(browser)):
        raise InvalidEmailProof()
    if await _identity(db, proof.email) is not None:
        raise InvalidEmailProof()
    password_hash = await hash_password(password)
    now = await _now(db)
    user = User(telegram_id=None, first_name=proof.display_name)
    db.add(user)
    await db.flush()
    db.add(ExternalIdentity(user_id=user.id, provider="email", subject=proof.email, verified_at=now))
    await db.flush()
    db.add(EmailCredential(email=proof.email, password_hash=password_hash, password_changed_at=now))
    await project_onboarding.initialize(db, user.id)
    grant = await web_auth.rotate_session(db, user.id, previous, "email", expires_by=proof.expires_at)
    proof.consumed_at = await _now(db)
    return grant


async def login(db, email, password, previous):
    await _serialize_address(db, email)
    credential = await db.get(EmailCredential, email)
    valid, refreshed = await check_password(credential.password_hash if credential else None, password)
    identity = await _identity(db, email)
    if not valid or identity is None:
        raise InvalidPassword()
    if refreshed:
        credential.password_hash = refreshed
    return await web_auth.rotate_session(db, identity.user_id, previous, "email")


async def _replace_password(db, credential, user_id, password, *, expires_by=None):
    new_hash = await hash_password(password)
    now = await _now(db)
    if expires_by is not None and expires_by <= now:
        raise InvalidEmailProof()
    credential.password_hash = new_hash
    credential.password_changed_at = now
    await db.execute(update(WebSession).where(
        WebSession.user_id == user_id, WebSession.revoked_at.is_(None),
    ).values(revoked_at=now))
    return now


async def reset_password(db, token, password):
    proof = await _live_proof(db, token, "reset")
    identity = await _identity(db, proof.email)
    credential = await db.get(EmailCredential, proof.email)
    if identity is None or credential is None or credential.password_changed_at != proof.credential_at:
        raise InvalidEmailProof()
    proof.consumed_at = await _replace_password(
        db, credential, identity.user_id, password, expires_by=proof.expires_at,
    )


async def change_password(db, user_id, cookie, old_password, new_password):
    email = await db.scalar(select(ExternalIdentity.subject).where(
        ExternalIdentity.provider == "email", ExternalIdentity.user_id == user_id,
    ))
    if email is None:
        raise InvalidPassword()
    await _serialize_address(db, email)
    session = await web_auth.authenticate(db, cookie)
    if session is None or session.user_id != user_id:
        raise web_auth.InvalidLogin()
    identity = await _identity(db, email)
    credential = await db.get(EmailCredential, email)
    valid, _ = await check_password(credential.password_hash if credential else None, old_password)
    if not valid or identity is None or identity.user_id != user_id:
        raise InvalidPassword()
    await _replace_password(db, credential, user_id, new_password)
    return await web_auth.rotate_session(db, user_id, None, "email")
