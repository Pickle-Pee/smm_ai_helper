"""Telegram input regression with real dispatcher and disposable backend state."""

import asyncio
from unittest.mock import AsyncMock

import httpx
from aiogram import Bot, types
from aiogram.methods import EditMessageText, SendMessage
from sqlalchemy import delete, func, select

from app.config import settings
from app.db import get_session
from app.main import app
from app.models import BrandProfile, Job, User
from app.routers.workflows import workflow
from bot import backend, project_navigation as nav
from bot.main import create_dispatcher
from tests.postgresql_support import mvp_database
from tests.test_telegram_navigation import OfflineProjects, close_dispatcher, update
from tests.test_web_auth_postgresql import actors
from tests.test_web_session_http import client


def test_previously_issued_image_button_resumes_partial_onboarding(mvp_database, actors, monkeypatch):
    actor = actors[0]
    monkeypatch.setattr(settings, "BOT_BACKEND_TOKEN", "onboarding-test-bot")
    monkeypatch.setattr(settings, "TELEGRAM_ONBOARDING_ENABLED", False)
    monkeypatch.setattr(settings, "TELEGRAM_ONBOARDING_MODE", "all-users")
    monkeypatch.setattr(workflow, "sessions", mvp_database)
    network = AsyncMock(side_effect=AssertionError("External HTTP is prohibited"))
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", network)

    async def database():
        async with mvp_database() as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_session, database)
    sent = []

    async def telegram(_bot, method):
        sent.append(method)
        if isinstance(method, SendMessage):
            return update(40 + len(sent), method.text, actor=actor).message
        return True

    monkeypatch.setattr(Bot, "__call__", telegram)
    project = OfflineProjects()
    onboarding = "/workflows/onboarding"

    async def run():
        async with client() as api:
            headers = backend.actor_headers(actor)

            async def request(method, path, owner, *, payload=None):
                assert owner == actor
                if path.startswith("/projects/context"):
                    return await project.request(method, path, owner, payload=payload)
                response = await api.request(method, path, headers=headers, json=payload)
                assert response.is_success
                return response.json()

            monkeypatch.setattr(backend, "request", request)
            dispatcher, bot = create_dispatcher(), Bot("123456:offline-token")
            state = dispatcher.fsm.get_context(bot=bot, chat_id=actor, user_id=actor)
            try:
                # The previously valid UI creates the markup itself.
                new = update(1, "/new", actor=actor)
                await dispatcher.feed_update(bot, new)
                button = next(button for row in sent[-1].reply_markup.inline_keyboard for button in row)
                sent_message = new.message.model_copy(update={
                    "message_id": 41, "from_user": types.User(id=bot.id, is_bot=True, first_name="Bot"),
                    "reply_markup": sent[-1].reply_markup,
                })

                monkeypatch.setattr(settings, "TELEGRAM_ONBOARDING_ENABLED", True)
                name = await api.put(onboarding + "/name", headers=headers,
                                     json={"name": "Synthetic", "answer_message_id": 2})
                assert name.json() == {"step": "product"}
                retained = "Synthetic book delivery"
                partial = await api.put(
                    "/workflows/profile?onboarding_step=product&answer_message_id=3",
                    headers=headers, json={"product_description": retained},
                )
                assert partial.json() == {"step": "audience"}
                async with mvp_database() as db:
                    before = await db.scalar(select(func.count()).select_from(Job))

                callback = types.CallbackQuery(id="previous-image-button", chat_instance="private-chat",
                    from_user=new.message.from_user, message=sent_message, data=button.callback_data)
                await dispatcher.feed_update(bot, types.Update(update_id=4, callback_query=callback))

                assert (await api.get(onboarding, headers=headers)).json() == {"step": "audience"}
                async with mvp_database() as db:
                    assert await db.scalar(select(func.count()).select_from(Job)) == before
                    profile = await db.scalar(select(BrandProfile).join(User).where(User.telegram_id == actor))
                    assert (profile.product_description, profile.audience) == (retained, None)
                network.assert_not_awaited()
                assert await state.get_state() is None
                assert not any(isinstance(method, EditMessageText) for method in sent)
                assert any(isinstance(method, SendMessage) and method.text == nav.ONBOARDING_QUESTIONS["audience"]
                           for method in sent)
            finally:
                await close_dispatcher(dispatcher, bot)
                async with mvp_database.begin() as db:
                    await db.execute(delete(BrandProfile).where(
                        BrandProfile.user_id.in_(select(User.id).where(User.telegram_id == actor))))

    asyncio.run(run())
