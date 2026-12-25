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
        {"thread": header, "items": [{"role": "assistant", "text": "Ранее сохранённый ответ", "seq": 25, "result_kind": "RUN"}], "prev_before_seq": 20},
        backend.BackendError("not found"),
        {"text": "🫖" * 1750, "pages": 3},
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
            await dp.feed_update(bot, update(5, f"/webresult {thread} 25 2", chat_id=-1, chat_type="group"))
            await dp.feed_update(bot, update(6, f"/webresult {thread} 25 2"))
            assert [call.args for call in request.await_args_list] == [
                ("GET", listing_path, 123),
                ("GET", detail_path, 123),
                ("GET", f"/internal/identity/linked-web-threads/{thread}/messages?limit=4", 123),
                ("GET", f"/internal/identity/linked-web-threads/{thread}/results?seq=25&page=2", 123),
            ]
            listing, history, link, revoked, page = [call.args[0] for call in sent.await_args_list]
            assert f"/webresult {thread} 25" in link.text and link.protect_content
            assert f"/webresult {thread} 25 1" in page.text and f"/webresult {thread} 25 3" in page.text
            assert len(page.text.encode("utf-16-le")) <= 8192 and page.protect_content
            assert str(thread) in listing.text
            assert "Ранее сохранённый ответ" in history.text
            assert f"/webthread {thread} 20" in history.text
            assert listing.protect_content and history.protect_content
            assert revoked.text.startswith("Диалог недоступен.")
        finally:
            await close_dispatcher(dp, bot)

    asyncio.run(run())


def test_continuation_dispatcher_preserves_native_event_id_and_checks_status(monkeypatch):
    for flag in ("WEB_API_ENABLED", "WEB_EMAIL_AUTH_ENABLED", "WEB_ACCOUNT_LINKING_ENABLED",
                 "WEB_WORKSPACE_ENABLED", "WEB_SHARED_HISTORY_ENABLED", "WEB_SHARED_HISTORY_WRITES_ENABLED"):
        monkeypatch.setattr(settings, flag, True)
    thread, message = uuid4(), uuid4()
    path = f"/internal/identity/linked-web-threads/{thread}/messages"
    request = AsyncMock(side_effect=[
        {"message_id": str(message), "state": "running", "text": None},
        {"message_id": str(message), "state": "completed", "text": "Ранее сохранённый ответ"},
    ])
    sent = AsyncMock(return_value=True)
    monkeypatch.setattr(backend, "request", request)
    monkeypatch.setattr(Bot, "__call__", sent)

    async def run():
        dp, bot = create_dispatcher(), Bot("123456:offline-token")
        try:
            await dp.feed_update(bot, update(1, f"/webreply {thread} First", chat_id=-1, chat_type="group"))
            assert not request.await_args_list
            await dp.feed_update(bot, update(41, f"/webreply {thread} Native continuation"))
            await dp.feed_update(bot, update(42, f"/webstatus {thread} {message}"))
            post, status = request.await_args_list
            assert post.args == ("POST", path, 123)
            assert post.kwargs == {"payload": {"telegram_message_id": 41, "text": "Native continuation"}}
            assert status.args == ("GET", f"{path}/{message}", 123) and not status.kwargs
            accepted, answer = [call.args[0] for call in sent.await_args_list]
            assert f"/webstatus {thread} {message}" in accepted.text
            assert answer.text == "Ранее сохранённый ответ"
            assert accepted.protect_content and answer.protect_content
        finally:
            await close_dispatcher(dp, bot)

    asyncio.run(run())


def test_source_dispatcher_reads_canonical_prefix_without_writing(monkeypatch):
    for flag in ("WEB_API_ENABLED", "WEB_EMAIL_AUTH_ENABLED", "WEB_ACCOUNT_LINKING_ENABLED",
                 "WEB_WORKSPACE_ENABLED", "WEB_SHARED_HISTORY_ENABLED", "WEB_SHARED_HISTORY_WRITES_ENABLED",
                 "WEB_TELEGRAM_ORIGIN_BRIDGE_ENABLED"):
        monkeypatch.setattr(settings, flag, True)
    thread = uuid4()
    request = AsyncMock(return_value={
        "items": [{"role": "assistant", "text": "Ранее сохранённый ответ источника"}],
        "previous_before_id": 45,
    })
    sent = AsyncMock(return_value=True)
    monkeypatch.setattr(backend, "request", request)
    monkeypatch.setattr(Bot, "__call__", sent)

    async def run():
        dp, bot = create_dispatcher(), Bot("123456:offline-token")
        try:
            await dp.feed_update(bot, update(1, f"/websource {thread}", chat_id=-1, chat_type="group"))
            assert not request.await_args_list
            await dp.feed_update(bot, update(2, f"/websource {thread} 51"))
            request.assert_awaited_once_with(
                "GET", f"/internal/identity/linked-web-threads/{thread}/telegram-origin?limit=4&before_id=51", 123,
            )
            output = sent.await_args.args[0]
            assert output.protect_content and "Ранее сохранённый ответ источника" in output.text
            assert f"/websource {thread} 45" in output.text
        finally:
            await close_dispatcher(dp, bot)

    asyncio.run(run())
