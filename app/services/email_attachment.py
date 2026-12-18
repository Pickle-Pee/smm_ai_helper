"""Attach a verified mailbox to the existing Telegram principal."""
from datetime import timedelta

from sqlalchemy import select, update

from app.models import ActiveAccountLink, EmailCredential, ExternalIdentity, User, WebSession
from app.services import email_auth, web_auth
from app.services.identity_service import IdentityService

TTL = timedelta(minutes=10)


async def fresh_telegram_session(db, session_id):
    session = await db.get(WebSession, session_id, with_for_update=True, populate_existing=True)
    now = await email_auth._now(db)
    if (session is None or session.proof_method != "telegram" or session.revoked_at is not None
            or session.created_at + TTL <= now or min(session.idle_expires_at, session.absolute_expires_at) <= now):
        raise email_auth.InvalidEmailProof()
    return session


async def attached_email(db, user_id, *, lock=False):
    query = select(ExternalIdentity).join(
        EmailCredential, (EmailCredential.identity_provider == ExternalIdentity.provider)
        & (EmailCredential.email == ExternalIdentity.subject),
    ).where(ExternalIdentity.user_id == user_id, EmailCredential.telegram_attachment.is_(True))
    if lock and not db.info.get("recovery_read"):
        query = query.with_for_update(read=True, of=ExternalIdentity)
    return await db.scalar(query)


async def telegram_actor(db, user_id):
    actor = await db.scalar(select(User.telegram_id).where(User.id == user_id))
    if actor is None or await IdentityService.resolve_telegram_user_id(db, actor) != user_id:
        return None
    return actor


async def start(db, session_id, email):
    session = await fresh_telegram_session(db, session_id)
    return await email_auth._make_proof(
        db, "attach", email, telegram_session_id=session.id, ttl=TTL,
        deliverable=await email_auth._identity(db, email) is None,
    )


async def confirm(db, session_id, cookie, token, password):
    proof = await email_auth._live_proof(db, token, "attach")
    if proof.telegram_session_id != session_id:
        raise email_auth.InvalidEmailProof()
    session = await fresh_telegram_session(db, session_id)
    owner = await db.get(User, session.user_id, with_for_update=True)
    existing_email = await db.scalar(select(ExternalIdentity.id).where(
        ExternalIdentity.user_id == owner.id, ExternalIdentity.provider == "email",
    ))
    if (existing_email is not None or await email_auth._identity(db, proof.email) is not None
            or await db.get(ActiveAccountLink, owner.id) is not None or await telegram_actor(db, owner.id) is None):
        raise email_auth.InvalidEmailProof()
    password_hash = await email_auth.hash_password(password)
    now = await email_auth._now(db)
    db.add(ExternalIdentity(user_id=owner.id, provider="email", subject=proof.email, verified_at=now))
    await db.flush()
    db.add(EmailCredential(email=proof.email, password_hash=password_hash, password_changed_at=now,
                           telegram_attachment=True))
    expires_by = min(proof.expires_at, session.created_at + TTL)
    grant = await web_auth.rotate_session(db, owner.id, cookie, "email", expires_by=expires_by)
    proof.consumed_at = await email_auth._now(db)
    return grant


async def unlink(db, session_id, user_id, password):
    identity = await attached_email(db, user_id)
    if identity is None:
        await email_auth.check_password(None, password)
        raise email_auth.InvalidPassword()
    await email_auth._serialize_address(db, identity.subject)
    session = await fresh_telegram_session(db, session_id)
    identity = await attached_email(db, session.user_id)
    if identity is None or await telegram_actor(db, session.user_id) is None:
        raise email_auth.InvalidPassword()
    credential = await db.get(EmailCredential, identity.subject, populate_existing=True)
    valid, _ = await email_auth.check_password(credential.password_hash, password)
    if not valid:
        raise email_auth.InvalidPassword()
    now = await email_auth._now(db)
    if session.created_at + TTL <= now:
        raise email_auth.InvalidEmailProof()
    await db.execute(update(WebSession).where(
        WebSession.user_id == session.user_id, WebSession.proof_method == "email", WebSession.revoked_at.is_(None),
    ).values(revoked_at=now))
    await db.delete(identity)
