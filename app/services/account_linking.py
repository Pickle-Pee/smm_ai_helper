"""Two-existing-account link transactions. HTTP and bot entrypoints are separate."""
from datetime import timedelta
from secrets import token_urlsafe
from uuid import uuid4

from sqlalchemy import delete, func, select, update

from app.models import (
    AccountLink, AccountLinkChallenge, ActiveAccountLink, BrandProfile, EmailCredential,
    ExternalIdentity, Organization, Project, User, WebSession,
)
from app.services import email_auth, organizations, telegram_attachment, web_auth
from app.services.identity_service import IdentityService
from app.services.project_history_service import ProjectHistoryService

TTL = timedelta(minutes=10)


class InvalidLink(ValueError):
    """Missing, expired, consumed or mismatched proof."""


class LinkConflict(ValueError):
    """An owner already participates in a different pair."""


async def _live_email_session(db, session_id):
    session = await db.get(WebSession, session_id, with_for_update=True, populate_existing=True)
    now = await email_auth._now(db)
    if (session is None or session.proof_method != "email" or session.revoked_at is not None
            or min(session.idle_expires_at, session.absolute_expires_at) <= now):
        raise InvalidLink()
    return session


async def _credential(db, user_id):
    return await db.scalar(select(EmailCredential).join(
        ExternalIdentity, (ExternalIdentity.provider == EmailCredential.identity_provider)
        & (ExternalIdentity.subject == EmailCredential.email),
    ).where(ExternalIdentity.user_id == user_id))


async def _email_proof(db, session_id, password):
    # Read only the server-supplied session ID initially. Lock credential then session.
    claimed_user = await db.scalar(select(WebSession.user_id).where(WebSession.id == session_id))
    credential = await _credential(db, claimed_user)
    if credential is None:
        await email_auth.check_password(None, password)
        raise InvalidLink()
    await email_auth._serialize_address(db, credential.email)
    session = await _live_email_session(db, session_id)
    await db.refresh(credential)
    valid, _ = await email_auth.check_password(credential.password_hash, password)
    if not valid or session.user_id != claimed_user:
        raise InvalidLink()
    return session, credential


async def _issue(db, direction, **proof):
    secret = token_urlsafe(32)
    now = await email_auth._now(db)
    db.add(AccountLinkChallenge(
        token_hash=web_auth._hash(secret), direction=direction, created_at=now, expires_at=now + TTL, **proof,
    ))
    return web_auth.Grant(secret, now + TTL)


async def start_email(db, session_id, password):
    session, credential = await _email_proof(db, session_id, password)
    return await _issue(db, "email", email_user_id=session.user_id, email_session_id=session.id,
                        password_at=credential.password_changed_at)


async def start_telegram(db, actor):
    owner = await IdentityService.resolve_telegram_user_id(db, actor)
    if owner is None:
        raise InvalidLink()
    return await _issue(db, "telegram", telegram_user_id=owner)


async def _challenge(db, secret):
    row = await db.get(AccountLinkChallenge, web_auth._hash(secret), with_for_update=True, populate_existing=True)
    if row is None or row.consumed_at is not None or row.expires_at <= await email_auth._now(db):
        raise InvalidLink()
    return row


async def prove_telegram(db, secret, actor):
    row = await _challenge(db, secret)
    owner = await IdentityService.resolve_telegram_user_id(db, actor)
    if row.direction != "email":
        raise InvalidLink()
    if telegram_attachment.enabled() and owner in (None, row.email_user_id):
        if row.telegram_user_id is not None or row.first_telegram_actor not in (None, actor):
            raise InvalidLink()
        if owner is not None:
            saved = await telegram_attachment.record(db, owner)
            if saved is None or saved.telegram_id != actor:
                raise InvalidLink()
        row.first_telegram_actor = actor
        return
    if row.first_telegram_actor is not None or owner is None or row.telegram_user_id not in (None, owner):
        raise InvalidLink()
    row.telegram_user_id = owner


async def prove_email(db, secret, session_id, password):
    row = await _challenge(db, secret)
    if row.direction != "telegram" or row.email_session_id not in (None, session_id):
        raise InvalidLink()
    session, credential = await _email_proof(db, session_id, password)
    row.email_user_id = session.user_id
    row.email_session_id = session.id
    row.password_at = credential.password_changed_at
    row.previewed_at = None


async def _lock_owners(db, *owners):
    await db.execute(select(User.id).where(User.id.in_(owners)).order_by(User.id).with_for_update())


async def _bound_pair(db, row, session_id):
    first_actor = row.first_telegram_actor
    if (row.email_session_id != session_id or row.email_user_id is None or (
        first_actor is None and (row.telegram_user_id is None or row.email_user_id == row.telegram_user_id)
    )):
        raise InvalidLink()
    credential = await _credential(db, row.email_user_id)
    if credential is None:
        raise InvalidLink()
    await email_auth._serialize_address(db, credential.email)
    session = await _live_email_session(db, session_id)
    await db.refresh(credential)
    if session.user_id != row.email_user_id or credential.password_changed_at != row.password_at:
        raise InvalidLink()
    if first_actor is not None:
        if not telegram_attachment.enabled() or credential.telegram_attachment:
            raise InvalidLink()
        return first_actor
    actor = await db.scalar(select(User.telegram_id).where(User.id == row.telegram_user_id))
    if actor is None or await IdentityService.resolve_telegram_user_id(db, actor) != row.telegram_user_id:
        raise InvalidLink()
    return actor


async def preview(db, secret, session_id):
    row = await _challenge(db, secret)
    actor = await _bound_pair(db, row, session_id)
    owners = (row.email_user_id, row.telegram_user_id) if row.first_telegram_actor is None else (row.email_user_id,)
    await _lock_owners(db, *owners)
    profile_owner = row.telegram_user_id
    if row.first_telegram_actor is None:
        await _matching_link(db, owners)
    else:
        try:
            _, existing = await telegram_attachment.candidate(db, row.email_user_id, actor)
        except telegram_attachment.ActorUnavailable:
            raise LinkConflict() from None
        if existing is not None:
            profile_owner = row.email_user_id
    now = await email_auth._now(db)
    if row.expires_at <= now:
        raise InvalidLink()
    row.previewed_at = now
    cap = 1000
    personal_org = organizations.active_query(row.email_user_id).with_only_columns(
        Organization.id,
    ).where(Organization.kind == "personal")
    web_projects = select(Project.id).where(Project.org_id.in_(personal_org)).limit(cap + 1)
    source_view = ProjectHistoryService.projection(actor)
    telegram_items = select(source_view.c.public_id).limit(cap + 1)
    profile = select(BrandProfile.id).where(BrandProfile.user_id == profile_owner).exists()
    # A first attachment has no Telegram profile yet. Its Web display name
    # represents the email owner and should not be presented as a Telegram name.
    telegram_name = await db.scalar(select(User.first_name).where(User.id == row.telegram_user_id))
    history_count = await db.scalar(select(func.count()).select_from(telegram_items.subquery()))
    project_count = await db.scalar(select(func.count()).select_from(web_projects.subquery()))
    return {
        "telegram_display_name": telegram_name,
        "telegram_history": min(history_count, cap),
        "telegram_history_has_more": history_count > cap,
        "telegram_brand": bool(await db.scalar(select(profile))),
        "web_projects": min(project_count, cap),
        "web_projects_has_more": project_count > cap,
    }


async def _matching_link(db, owners):
    for owner in owners:
        credential = await _credential(db, owner)
        if ((credential is not None and credential.telegram_attachment)
                or await telegram_attachment.record(db, owner) is not None):
            raise LinkConflict()
    links = list((await db.scalars(select(ActiveAccountLink).where(ActiveAccountLink.user_id.in_(owners)))).all())
    if not links:
        return None
    if len(links) != 2 or links[0].link_id != links[1].link_id:
        raise LinkConflict()
    link = await db.get(AccountLink, links[0].link_id)
    if link is None or link.revoked_at is not None or (link.email_user_id, link.telegram_user_id) != owners:
        raise LinkConflict()
    return link


async def confirm(db, secret, session_id, *, confirmed):
    if confirmed is not True:
        raise InvalidLink()
    row = await _challenge(db, secret)
    if row.previewed_at is None:
        raise InvalidLink()
    actor = await _bound_pair(db, row, session_id)
    if row.first_telegram_actor is not None:
        await _lock_owners(db, row.email_user_id)
        try:
            owner, existing = await telegram_attachment.candidate(db, row.email_user_id, actor)
            now = await email_auth._now(db)
            if row.expires_at <= now:
                raise InvalidLink()
            await telegram_attachment.activate(db, owner, existing, actor, now)
        except telegram_attachment.ActorUnavailable:
            raise LinkConflict() from None
        row.consumed_at = now
        return None
    owners = (row.email_user_id, row.telegram_user_id)
    await _lock_owners(db, *owners)
    now = await email_auth._now(db)
    if row.expires_at <= now:
        raise InvalidLink()
    link = await _matching_link(db, owners)
    if link is None:
        link = AccountLink(id=uuid4(), email_user_id=owners[0], telegram_user_id=owners[1], created_at=now)
        db.add(link)
        await db.flush()
        db.add_all([ActiveAccountLink(user_id=owner, link_id=link.id) for owner in owners])
    row.consumed_at = now
    await db.flush()
    return link.id


async def _active_link(db, user_id, *, read):
    membership = await db.get(ActiveAccountLink, user_id, populate_existing=True)
    if membership is None:
        return None
    query = select(AccountLink).where(
        AccountLink.id == membership.link_id, AccountLink.revoked_at.is_(None),
    )
    if not read or not db.info.get("recovery_read"):
        query = query.with_for_update(read=read)
    link = await db.scalar(query.execution_options(populate_existing=True))
    if link is None or user_id not in (link.email_user_id, link.telegram_user_id):
        return None
    return link


async def linked_telegram_source(db, email_owner):
    """Resolve a source in the resource read transaction. Never use as a write author."""
    link = await _active_link(db, email_owner, read=True)
    if link is None or link.email_user_id != email_owner or await _credential(db, email_owner) is None:
        return None
    actor = await db.scalar(select(User.telegram_id).where(User.id == link.telegram_user_id))
    if actor is None or await IdentityService.resolve_telegram_user_id(db, actor) != link.telegram_user_id:
        return None
    return link.telegram_user_id, actor


async def linked_web_grant(db, actor):
    """Resolve the active grant for a trusted Telegram actor inside the source transaction."""
    owner = await IdentityService.resolve_telegram_user_id(db, actor)
    if owner is None:
        return None
    link = await _active_link(db, owner, read=True)
    if link is None or link.telegram_user_id != owner or await _credential(db, link.email_user_id) is None:
        return None
    return link


async def linked_web_source(db, actor):
    link = await linked_web_grant(db, actor)
    return link.email_user_id if link is not None else None


async def unlink(db, session_id, password):
    session, _ = await _email_proof(db, session_id, password)
    if telegram_attachment.enabled() and await telegram_attachment.record(db, session.user_id) is not None:
        await _lock_owners(db, session.user_id)
        attached = await telegram_attachment.record(db, session.user_id, lock="update")
        if attached.revoked_at is not None:
            raise InvalidLink()
        now = await email_auth._now(db)
        attached.revoked_at = now
        await db.execute(update(WebSession).where(
            WebSession.user_id == session.user_id,
            WebSession.proof_method == "telegram", WebSession.revoked_at.is_(None),
        ).values(revoked_at=now))
        # Keep the original email method available, but rotate away the current UI session.
        session.revoked_at = now
        return
    membership = await db.get(ActiveAccountLink, session.user_id)
    initial = await db.get(AccountLink, membership.link_id) if membership is not None else None
    if initial is None or initial.email_user_id != session.user_id or initial.revoked_at is not None:
        raise InvalidLink()
    owners = (initial.email_user_id, initial.telegram_user_id)
    await _lock_owners(db, *owners)
    link = await _active_link(db, session.user_id, read=False)
    if link is None or link.id != initial.id:
        raise InvalidLink()
    now = await email_auth._now(db)
    link.revoked_at = now
    await db.execute(delete(ActiveAccountLink).where(ActiveAccountLink.link_id == link.id))
    await db.execute(update(WebSession).where(
        WebSession.user_id.in_(owners), WebSession.revoked_at.is_(None),
    ).values(revoked_at=now))
