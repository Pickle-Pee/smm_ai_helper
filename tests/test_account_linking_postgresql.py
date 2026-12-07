import asyncio
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import delete, select

from app.models import AccountLink, AccountLinkChallenge, ActiveAccountLink, EmailAuthProof, Project, User
from app.services import account_linking as links, email_auth, organizations, project_onboarding, web_auth
from tests.postgresql_support import mvp_database

PASSWORD = "fixture account password"
BROWSER_PROOF = "fixture browser proof"


@pytest.mark.parametrize("direction", ["email", "telegram"])
def test_two_existing_owners_link_and_unlink_without_moving_projects(mvp_database, direction):
    async def run():
        async def call(fn, *args, **kwargs):
            async with mvp_database.begin() as db:
                return await fn(db, *args, **kwargs)

        address = f"link-{uuid.uuid4().hex}@example.test"
        actor, other_actor = [uuid.uuid4().int >> 80 for _ in range(2)]
        delivery = await call(email_auth.start_registration, address, "Email owner", BROWSER_PROOF)
        email_grant = await call(email_auth.register, delivery.token, BROWSER_PROOF, PASSWORD, None)
        email_session = await call(web_auth.authenticate, email_grant.secret)
        async with mvp_database.begin() as db:
            telegram, other = User(telegram_id=actor, first_name="Telegram owner"), User(telegram_id=other_actor)
            db.add_all([telegram, other])
            await db.flush()
            telegram_id, other_id = telegram.id, other.id
            await project_onboarding.initialize(db, telegram_id)
        telegram_grant = await call(web_auth.rotate_session, telegram_id, None, "telegram")
        other_browser = await call(email_auth.login, address, PASSWORD, None)
        other_session = await call(web_auth.authenticate, other_browser.secret)
        owners = [email_session.user_id, telegram_id, other_id]

        async def proves_pair(requested_direction):
            if requested_direction == "email":
                grant = await call(links.start_email, email_session.id, PASSWORD)
                await call(links.prove_telegram, grant.secret, actor)
                with pytest.raises(links.InvalidLink):
                    await call(links.prove_telegram, grant.secret, other_actor)
            else:
                grant = await call(links.start_telegram, actor)
                await call(links.prove_email, grant.secret, email_session.id, PASSWORD)
                with pytest.raises(links.InvalidLink):
                    await call(links.prove_email, grant.secret, other_session.id, PASSWORD)
            return grant

        try:
            async with mvp_database() as db:
                selection = select(Project.id, Project.org_id, Project.created_by).where(Project.created_by.in_(owners)).order_by(Project.id)
                before = (await db.execute(selection)).all()
                telegram_orgs = await organizations.active_memberships(db, telegram_id)
            grant = await proves_pair(direction)
            with pytest.raises(links.InvalidLink):
                await call(links.confirm, grant.secret, email_session.id, confirmed=True)
            with pytest.raises(links.InvalidLink):
                await call(links.preview, grant.secret, other_session.id)
            summary = await call(links.preview, grant.secret, email_session.id)
            assert summary == {
                "telegram_display_name": "Telegram owner", "telegram_history": 0,
                "telegram_history_has_more": False, "telegram_brand": False,
                "web_projects": 1, "web_projects_has_more": False,
            }
            for session_id, flag in [(email_session.id, False), (other_session.id, True)]:
                with pytest.raises(links.InvalidLink):
                    await call(links.confirm, grant.secret, session_id, confirmed=flag)
            assert await call(links.linked_web_source, actor) is None
            retry = await proves_pair(direction)
            await call(links.preview, retry.secret, email_session.id)
            created, replayed = await asyncio.gather(
                call(links.confirm, grant.secret, email_session.id, confirmed=True),
                call(links.confirm, retry.secret, email_session.id, confirmed=True),
            )
            assert replayed == created
            with pytest.raises(links.InvalidLink):
                await call(links.confirm, grant.secret, email_session.id, confirmed=True)

            foreign = await call(links.start_telegram, other_actor)
            await call(links.prove_email, foreign.secret, email_session.id, PASSWORD)
            with pytest.raises(links.LinkConflict):
                await call(links.preview, foreign.secret, email_session.id)
            assert await call(links.linked_telegram_source, email_session.user_id) == (telegram_id, actor)
            assert await call(links.linked_web_source, actor) == email_session.user_id
            assert await call(links.linked_web_source, other_actor) is None
            assert await call(organizations.active_memberships, telegram_id) == telegram_orgs

            with pytest.raises(links.InvalidLink):
                await call(links.unlink, email_session.id, "wrong password")
            await call(links.unlink, email_session.id, PASSWORD)
            assert await call(links.linked_telegram_source, email_session.user_id) is None
            assert await call(links.linked_web_source, actor) is None
            assert await call(web_auth.authenticate, telegram_grant.secret) is None
            assert await call(web_auth.authenticate, email_grant.secret) is None
            async with mvp_database() as db:
                assert (await db.execute(selection)).all() == before
                assert (await db.get(User, telegram_id)).telegram_id == actor
                assert (await db.get(AccountLink, created)).revoked_at is not None
        finally:
            async with mvp_database.begin() as db:
                audit = select(AccountLink.id).where(AccountLink.email_user_id == email_session.user_id)
                await db.execute(delete(EmailAuthProof).where(EmailAuthProof.email == address))
                await db.execute(delete(ActiveAccountLink).where(ActiveAccountLink.link_id.in_(audit)))
                await db.execute(delete(AccountLink).where(AccountLink.id.in_(audit)))
                await db.execute(delete(AccountLinkChallenge).where(AccountLinkChallenge.telegram_user_id.in_(owners)))
                await db.execute(delete(User).where(User.id.in_(owners)))

    asyncio.run(run())


def test_expired_link_is_never_bound(mvp_database):
    async def run():
        actor = uuid.uuid4().int >> 80
        async with mvp_database.begin() as db:
            user = User(telegram_id=actor)
            db.add(user)
            await db.flush()
            owner_id = user.id
            grant = await links.start_telegram(db, actor)
            await db.flush()
            row = await db.get(AccountLinkChallenge, web_auth._hash(grant.secret))
            row.created_at -= timedelta(minutes=20)
            row.expires_at -= timedelta(minutes=20)
        try:
            async with mvp_database.begin() as db:
                with pytest.raises(links.InvalidLink):
                    await links.confirm(db, grant.secret, -1, confirmed=True)
        finally:
            async with mvp_database.begin() as db:
                await db.execute(delete(User).where(User.id == owner_id))

    asyncio.run(run())
