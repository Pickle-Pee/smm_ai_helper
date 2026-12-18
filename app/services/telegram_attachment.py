"""A reserved Telegram actor may gain and lose Web access without reassigning the actor."""
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError

from app.config import settings
from app.models import ActiveAccountLink, Conversation, FirstTelegramAttachment, User


class ActorUnavailable(ValueError):
    """The Telegram actor now has an incompatible owner or native history."""


def enabled():
    return (settings.WEB_API_ENABLED and settings.WEB_EMAIL_AUTH_ENABLED and settings.WEB_ACCOUNT_LINKING_ENABLED
            and settings.WEB_FIRST_TELEGRAM_ATTACHMENT_ENABLED)


async def record(db, user_id, *, lock=None):
    query = select(FirstTelegramAttachment).where(FirstTelegramAttachment.user_id == user_id)
    if lock is not None and not (lock == "share" and db.info.get("recovery_read")):
        query = query.with_for_update(read=lock == "share")
    return await db.scalar(query.execution_options(populate_existing=True))


async def allowed_web_login(db, user_id, issued_at, *, lock=None):
    grant = await record(db, user_id, lock=lock)
    return grant is None or (
        enabled() and grant.revoked_at is None and issued_at >= grant.activated_at
    )


async def archive_actor(db, user_id):
    if not enabled():
        return None
    grant = await record(db, user_id, lock="share")
    return grant.telegram_id if grant is not None and grant.revoked_at is None else None


async def candidate(db, user_id, actor):
    owner = await db.get(User, user_id, populate_existing=True)
    if owner is None or await db.get(ActiveAccountLink, user_id) is not None:
        raise ActorUnavailable()
    existing = await record(db, user_id, lock="update")
    if existing is not None and actor == owner.telegram_id == existing.telegram_id:
        return owner, existing
    actor_owner = await db.scalar(select(User.id).where(User.telegram_id == actor))
    prefix = f"tg:{actor}"
    prior_history = await db.scalar(select(select(Conversation.user_id).where(
        or_(Conversation.user_id == prefix, Conversation.user_id.startswith(prefix + ":")),
    ).exists()))
    if owner.telegram_id is not None or existing is not None or actor_owner is not None or prior_history:
        raise ActorUnavailable()
    return owner, None


async def activate(db, owner, existing, actor, now):
    if existing is not None:
        if existing.revoked_at is not None:
            existing.activated_at = now
            existing.revoked_at = None
        return existing
    try:
        async with db.begin_nested():
            existing = FirstTelegramAttachment(user_id=owner.id, telegram_id=actor, activated_at=now)
            db.add(existing)
            await db.flush()
            owner.telegram_id = actor
            await db.flush()
    except IntegrityError:
        # Concurrent native onboarding may claim the unique actor first.
        raise ActorUnavailable() from None
    return existing
