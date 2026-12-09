"""Private Telegram routing against deterministic shared-history responses."""

import asyncio
from unittest.mock import AsyncMock
from uuid import uuid4

from aiogram import Bot

from app.config import settings
from bot import backend
from bot.main import create_dispatcher
from tests.test_telegram_navigation import close_dispatcher, update


def test_private_bot_can_list_and_page_linked_web_history(monkeypatch):
    for flag in ("WEB_API_ENABLED", "WEB_EMAIL_AUTH_ENABLED", "WEB_ACCOUNT_LINKING_ENABLED",
                 "WEB_WORKSPACE_ENABLED", "WEB_SHARED_HISTORY_ENABLED"):
        monkeypatch.setattr(settings, flag, True)
    project, thread = uuid4(), uuid4()
    listing_path = f"/internal/identity/linked-web-threads?project_id={project}&offset=0&limit=10"
    detail_path = f"/internal/identity/linked-web-threads/{thread}/messages?limit=4&before_seq=27"
    header = {"id": str(thread), "title": "Сохранённый диалог Web", "source_channel": "web"}
    request = AsyncMock(side_effect=[
        {"items": [header], "next_offset": None},
        {"thread": header, "items": [{"role": "assistant", "text": "Ранее сохранённый ответ"}], "prev_before_seq": 20},
        backend.BackendError("not found"),
    ])
    sent = AsyncMock(return_value=True)
    monkeypatch.setattr(backend, "request", request)
    monkeypatch.setattr(Bot, "__call__", sent)

    async def run():
        dp, bot = create_dispatcher(), Bot("123456:offline-token")
        try:
            await dp.feed_update(bot, update(1, f"/webthreads {project}", chat_id=-1, chat_type="group"))
            assert not request.await_args_list
            await dp.feed_update(bot, update(2, f"/webthreads {project}"))
            await dp.feed_update(bot, update(3, f"/webthread {thread} 27"))
            await dp.feed_update(bot, update(4, f"/webthread {thread}"))
            assert [call.args for call in request.await_args_list] == [
                ("GET", listing_path, 123),
                ("GET", detail_path, 123),
                ("GET", f"/internal/identity/linked-web-threads/{thread}/messages?limit=4", 123),
            ]
            listing, history, revoked = [call.args[0] for call in sent.await_args_list]
            assert str(thread) in listing.text
            assert "Ранее сохранённый ответ" in history.text
            assert f"/webthread {thread} 20" in history.text
            assert listing.protect_content and history.protect_content
            assert revoked.text.startswith("Диалог недоступен.")
        finally:
            await close_dispatcher(dp, bot)

    asyncio.run(run())
