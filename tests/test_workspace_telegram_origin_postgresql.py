"""The source pointer preserves native ownership and freezes an accepted Telegram prefix."""

import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from app.config import settings
from app.models import AccountLink, AccountLinkChallenge, ActiveAccountLink, Conversation, EmailAuthProof
from app.models import Message, Project, ProjectBrand, User
from app.services import account_linking as links, email_auth, web_auth
from app.services import workspace_telegram_delegation as delegation
from app.services import workspace_telegram_origins as origins
from app.services.workspace_execution import WorkspaceAccessChanged
from app.web_security import WebFailure, WebPrincipal
from tests.postgresql_support import mvp_database


PASSWORD = "fixture delegated password"
BROWSER_PROOF = "fixture verified browser"


def test_attach_exact_native_conversation_and_fence_cutoff_after_rotation(mvp_database, monkeypatch):
    for flag in ("WEB_API_ENABLED", "WEB_EMAIL_AUTH_ENABLED", "WEB_ACCOUNT_LINKING_ENABLED",
                 "WEB_WORKSPACE_ENABLED", "WEB_SHARED_HISTORY_ENABLED", "WEB_SHARED_HISTORY_WRITES_ENABLED",
                 "WEB_TELEGRAM_ORIGIN_BRIDGE_ENABLED"):
        monkeypatch.setattr(settings, flag, True)

    async def run():
        async def call(fn, *args, **kwargs):
            async with mvp_database.begin() as db:
                return await fn(db, *args, **kwargs)

        async def bind(principal, actor):
            challenge = await call(links.start_email, principal.session.id, PASSWORD)
            await call(links.prove_telegram, challenge.secret, actor)
            await call(links.preview, challenge.secret, principal.session.id)
            return await call(links.confirm, challenge.secret, principal.session.id, confirmed=True)

        email = f"w3-source-{uuid4().hex}@example.test"
        actor, foreign_actor = [uuid4().int >> 80 for _ in range(2)]
        proof = await call(email_auth.start_registration, email, "Workspace owner", BROWSER_PROOF)
        web_grant = await call(email_auth.register, proof.token, BROWSER_PROOF, PASSWORD, None)
        principal = WebPrincipal(await call(web_auth.authenticate, web_grant.secret))
        resource_owner = principal.user_id
        async with mvp_database.begin() as db:
            sender, stranger = User(telegram_id=actor), User(telegram_id=foreign_actor)
            db.add_all([sender, stranger])
            await db.flush()
            author_id, foreign_id = sender.id, stranger.id
            project = await db.scalar(select(Project).where(Project.default_for_user == resource_owner))
            project_id = project.id
            brand = await db.get(ProjectBrand, project_id)
            brand.product_description = "Ready test product"
            native, foreign, legacy = f"tg:{actor}:new:8", f"tg:{foreign_actor}:new:8", f"tg:{actor}"
            db.add_all(Conversation(user_id=identity) for identity in (native, foreign, legacy))
            await db.flush()
            db.add_all([
                Message(user_id=native, role="system", text="Admin-only metadata"),
                Message(user_id=native, role="user", text="Настоящий Telegram-вопрос"),
                Message(user_id=native, role="assistant", text="Проверенный Telegram-ответ"),
                Message(user_id=native, role="user", text="Unconfirmed trailing question"),
                Message(user_id=foreign, role="assistant", text="Forbidden foreign response"),
                Message(user_id=legacy, role="assistant", text="Old archive"),
            ])
        owners = (resource_owner, author_id, foreign_id)
        try:
            old_link = await bind(principal, actor)
            with pytest.raises(WebFailure) as unproved:
                await call(origins.attach, principal, project_id, "c:9")
            assert unproved.value.status == 404
            with pytest.raises(WebFailure) as archive:
                await call(origins.attach, principal, project_id, "l:chat")
            assert archive.value.status == 404

            thread = await call(origins.attach, principal, project_id, "c:8")
            same = await call(origins.attach, principal, project_id, "c:8")
            assert thread.id == same.id and thread.origin_channel == "telegram"
            prefix = await call(origins.read_web, principal, thread.id, 50, None)
            assert prefix.source_public_id == "c:8" and prefix.source_author.id == author_id != resource_owner
            assert [(item.role, item.text) for item in prefix.items] == [
                ("user", "Настоящий Telegram-вопрос"), ("assistant", "Проверенный Telegram-ответ"),
            ]
            grant = await call(delegation.resolve, actor, thread.id)
            assert grant.origin_binding_id is not None
            assert await call(origins.read_bot, actor, thread.id, 50, None) == prefix
            with pytest.raises(WorkspaceAccessChanged):
                await call(origins.read_bot, foreign_actor, thread.id, 50, None)

            async with mvp_database.begin() as db:
                db.add(Message(user_id=native, role="assistant", text="Native answer after the cutoff"))
            assert await call(origins.read_web, principal, thread.id, 50, None) == prefix
            await call(delegation.set_write_grant, principal, thread.id, False)
            await call(delegation.set_write_grant, principal, thread.id, True)
            rotated = await call(delegation.resolve, actor, thread.id)
            assert rotated.grant_version != grant.grant_version
            assert not hasattr(rotated, "origin_binding_id")
            with pytest.raises(WorkspaceAccessChanged):
                await call(delegation.resolve, actor, thread.id, expected=grant)
            with pytest.raises(WebFailure):
                await call(origins.read_web, principal, thread.id, 50, None)

            await call(links.unlink, principal.session.id, PASSWORD)
            with pytest.raises(WorkspaceAccessChanged):
                await call(origins.read_bot, actor, thread.id, 50, None)
            web_grant = await call(email_auth.login, email, PASSWORD, None)
            principal = WebPrincipal(await call(web_auth.authenticate, web_grant.secret))
            assert await bind(principal, actor) != old_link
            with pytest.raises(WebFailure):
                await call(origins.read_web, principal, thread.id, 50, None)
            reattached = await call(origins.attach, principal, project_id, "c:8")
            assert reattached.id != thread.id
            new_prefix = await call(origins.read_web, principal, reattached.id, 50, None)
            assert new_prefix.items[-1].text == "Native answer after the cutoff"
            async with mvp_database() as db:
                assert await db.get(Conversation, native) is not None
                assert len((await db.scalars(select(Message).where(Message.user_id == native))).all()) == 5
        finally:
            async with mvp_database.begin() as db:
                audit = select(AccountLink.id).where(AccountLink.email_user_id == resource_owner)
                await db.execute(delete(EmailAuthProof).where(EmailAuthProof.email == email))
                await db.execute(delete(ActiveAccountLink).where(ActiveAccountLink.link_id.in_(audit)))
                await db.execute(delete(AccountLink).where(AccountLink.id.in_(audit)))
                await db.execute(delete(AccountLinkChallenge).where(AccountLinkChallenge.telegram_user_id.in_(owners)))
                await db.execute(delete(User).where(User.id.in_(owners)))
                await db.execute(delete(Message).where(Message.user_id.in_((native, foreign, legacy))))
                await db.execute(delete(Conversation).where(Conversation.user_id.in_((native, foreign, legacy))))

    asyncio.run(run())
