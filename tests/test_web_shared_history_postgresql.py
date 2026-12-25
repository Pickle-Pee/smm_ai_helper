"""The same saved Workspace rows become visible only to the explicitly linked actor."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, func, select

from app.config import settings
from app.db import get_session
from app.main import app
from app.marketing_copilot.api_contracts import Findings, Finding, Post, RoadmapSection, RunResponse, RunStatus, Strategy, StrategySection
from app.models import AccountLink, AccountLinkChallenge, ActiveAccountLink, EmailAuthProof, Project, User
from app.models import WorkspaceMessage, WorkspaceResultSnapshot, WorkspaceThread
from app.routers import web_shared_history as router
from app.services import account_linking as links, email_auth, web_auth, web_shared_history, web_telegram_archive, workspace_results
from app.web_security import SESSION
from app.web_workspace_dto import WebChatReply
from tests.postgresql_support import mvp_database
from tests.test_web_session_http import ORIGIN, client, configured


PASSWORD = "fixture account password"
BROWSER_PROOF = "fixture browser proof"
BOT_TOKEN = "private fixture token"
BOT_COLLECTION = "/internal/identity/linked-web-threads"


def test_saved_strategy_preserves_research_calendar_funnel_and_post():
    ordinary_section = StrategySection(text="Стратегия", items=["Базовое действие"])
    strategy = Strategy(
        **{key: ordinary_section for key in web_telegram_archive.STRATEGY_HEADINGS if key != "roadmap"},
        roadmap=RoadmapSection(text="Календарь", items=[f"Неделя {week}. Действие" for week in range(1, 9)]),
        funnel_report=["Стоимость записи — 600 ₽", "Стоимость визита — 800 ₽"],
    )
    run = RunResponse(
        run_id="a" * 64, status=RunStatus.COMPLETED, strategy=strategy,
        limitations=["Market research was not supplied."],
        details=[
            Findings(kind="market_analysis", findings=[
                Finding(topic="Рынок", text="Наблюдение с источником", kind="OBSERVATION", confidence="MEDIUM"),
            ]),
            Post(headline="Образовательный пост", body="Текст публикации", cta="Оставьте заявку"),
        ],
    )
    payload = run.model_dump(mode="json")
    snapshot = SimpleNamespace(
        kind="RUN", schema_version=run.schema_version, payload=payload,
        payload_hash=workspace_results.canonical_hash(payload),
    )

    rendered = web_shared_history.saved_reply(snapshot)

    assert "Неделя 8. Действие" in rendered
    assert "Стоимость записи — 600 ₽" in rendered
    assert "Стоимость визита — 800 ₽" in rendered
    assert "Образовательный пост\n\nТекст публикации\n\nОставьте заявку" in rendered
    assert "Наблюдение с источником" in rendered
    full = web_shared_history.saved_reply(snapshot, full=True)
    assert "Наблюдение, средняя уверенность." in full
    assert "Источники исследования рынка не предоставлены." in full
    assert "Market research" not in full and "MEDIUM" not in full


def test_long_saved_strategy_keeps_complete_funnel_once_and_marks_preview():
    section = StrategySection(text="Стратегия. " * 120, items=["Действие"])
    lines = ["Записи — 600 ₽ (24000 ₽ ÷ 40).", "Визиты — 800 ₽ (24000 ₽ ÷ 30).", "Не прогноз."]
    strategy = Strategy(**dict.fromkeys(web_telegram_archive.STRATEGY_HEADINGS, section), funnel_report=lines)
    run = RunResponse(run_id="a" * 64, status=RunStatus.COMPLETED, strategy=strategy)
    payload = run.model_dump(mode="json")
    snapshot = SimpleNamespace(kind="RUN", schema_version=run.schema_version, payload=payload,
                               payload_hash=workspace_results.canonical_hash(payload))
    text = web_shared_history.saved_reply(snapshot)
    assert len(text) <= 4000 and text.count("\n".join(lines)) == 1
    full = web_shared_history.saved_reply(snapshot, full=True)
    assert len(full) > 4000 and full.count(section.text) == len(web_telegram_archive.STRATEGY_HEADINGS)
    assert "сокращён" in text
    assert web_shared_history.saved_reply(snapshot) == text
    assert workspace_results.canonical_hash(payload) == snapshot.payload_hash
    snapshot.payload_hash = "0" * 64
    assert web_shared_history.saved_reply(snapshot) is None


@pytest.mark.parametrize("long_run", [False, True])
def test_explicit_share_reads_existing_sequence_and_revokes_on_unlink(mvp_database, configured, monkeypatch, long_run):
    async def database():
        async with mvp_database() as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_session, database)
    for flag in ("WEB_EMAIL_AUTH_ENABLED", "WEB_ACCOUNT_LINKING_ENABLED", "WEB_WORKSPACE_ENABLED"):
        monkeypatch.setattr(settings, flag, True)
    monkeypatch.setattr(settings, "BOT_BACKEND_TOKEN", BOT_TOKEN)
    monkeypatch.setattr(router, "limit_bot_operation", AsyncMock())
    no_generation = AsyncMock(side_effect=AssertionError("history read started generation"))
    monkeypatch.setattr(workspace_results, "store_snapshot", no_generation)

    async def call(fn, *args, **kwargs):
        async with mvp_database.begin() as db:
            return await fn(db, *args, **kwargs)

    async def browser_session(browser, secret, *, with_csrf=True):
        browser.headers["Origin"] = ORIGIN
        browser.cookies.set(SESSION, secret, domain="browser.test", path="/")
        if with_csrf:
            token = await browser.get("/v2/auth/csrf")
            assert token.status_code == 200, token.text
            browser.headers["X-CSRF-Token"] = token.json()["csrf_token"]

    async def run():
        address = f"w3-{uuid4().hex}@example.test"
        actor, stranger_actor = [uuid4().int >> 80 for _ in range(2)]
        delivery = await call(email_auth.start_registration, address, "Web owner", BROWSER_PROOF)
        web_grant = await call(email_auth.register, delivery.token, BROWSER_PROOF, PASSWORD, None)
        session = await call(web_auth.authenticate, web_grant.secret)
        web_owner = session.user_id
        async with mvp_database.begin() as db:
            telegram, stranger = User(telegram_id=actor), User(telegram_id=stranger_actor)
            db.add_all([telegram, stranger])
            await db.flush()
            telegram_owner, stranger_owner = telegram.id, stranger.id
            project_id = await db.scalar(select(Project.id).where(Project.default_for_user == web_owner))
        owners = (web_owner, telegram_owner, stranger_owner)

        async def link_accounts(current_session):
            grant = await call(links.start_email, current_session.id, PASSWORD)
            await call(links.prove_telegram, grant.secret, actor)
            await call(links.preview, grant.secret, current_session.id)
            return await call(links.confirm, grant.secret, current_session.id, confirmed=True)

        try:
            async with client() as browser, client() as bot, client() as stranger_browser:
                await browser_session(browser, web_grant.secret, with_csrf=False)
                stranger_grant = await call(web_auth.rotate_session, stranger_owner, None, "email")
                await browser_session(stranger_browser, stranger_grant.secret)
                csrf = (await browser.get("/v2/auth/csrf")).json()["csrf_token"]
                created = await browser.post(f"/v2/projects/{project_id}/threads", headers={"X-CSRF-Token": csrf},
                                             json={"kind": "copilot", "title": "Shared Workspace dialogue"})
                assert created.status_code == 201, created.text
                thread_id = UUID(created.json()["id"])
                target = f"/v2/threads/{thread_id}/telegram-share"
                messages = f"/v2/threads/{thread_id}/messages"
                bot_messages = f"{BOT_COLLECTION}/{thread_id}/messages"
                bot_headers = {"Authorization": f"Bearer {BOT_TOKEN}", "X-Telegram-User-ID": str(actor)}
                foreign_headers = {**bot_headers, "X-Telegram-User-ID": str(stranger_actor)}

                assert (await browser.get("/v2/me")).json()["features"]["telegram_thread_sharing"] is False
                assert (await browser.get(target)).json()["code"] == "feature_disabled"
                assert (await bot.get(bot_messages, headers=bot_headers)).status_code == 403
                monkeypatch.setattr(settings, "WEB_SHARED_HISTORY_ENABLED", True)
                assert (await browser.get("/v2/me")).json()["features"]["telegram_thread_sharing"] is True
                assert (await browser.put(target)).json()["code"] == "csrf_failed"
                browser.headers["X-CSRF-Token"] = csrf
                assert (await browser.get(target)).json()["active"] is False
                assert (await browser.put(target)).json()["code"] == "telegram_identity_required"
                first_link = await link_accounts(session)
                assert (await bot.get(bot_messages, headers=bot_headers)).status_code == 404
                assert (await bot.get(bot_messages, headers={"X-Telegram-User-ID": str(actor)})).status_code == 401
                assert (await stranger_browser.put(target)).status_code == 404
                assert (await browser.put(target, headers={"X-Telegram-User-ID": str(actor)})).status_code == 401

                granted = await browser.put(target)
                assert granted.status_code == 200, granted.text
                assert granted.json() == {"schema_version": "web_api.v2", "active": True}
                assert (await browser.put(target)).json() == granted.json()
                assert granted.headers["Cache-Control"] == "private, no-store"
                listing = await bot.get(BOT_COLLECTION, headers=bot_headers, params={"project_id": str(project_id)})
                assert listing.json()["items"] == [
                    {"id": str(thread_id), "title": "Shared Workspace dialogue", "source_channel": "web"},
                ]
                assert (await bot.get(bot_messages, headers=foreign_headers)).status_code == 404

                request_id = uuid4()
                reply = WebChatReply(reply="A saved reply", follow_up_question=None).model_dump(mode="json")
                kind, schema = "CHAT_REPLY", "web_chat.v1"
                if long_run:
                    section = StrategySection(text="Стратегия 🫖 " * 90, items=["Действие"])
                    strategy = Strategy(**dict.fromkeys(web_telegram_archive.STRATEGY_HEADINGS, section),
                                        funnel_report=["Стоимость визита — 800 ₽"], limitations=["Только для пилота"])
                    reply = RunResponse(run_id="a" * 64, status=RunStatus.COMPLETED, strategy=strategy).model_dump(mode="json")
                    kind, schema = "RUN", "copilot_api.v1"
                snapshot = SimpleNamespace(kind=kind, schema_version=schema, payload=reply,
                                           payload_hash=workspace_results.canonical_hash(reply))
                async with mvp_database.begin() as db:
                    db.add(WorkspaceMessage(id=request_id, thread_id=thread_id, author_id=web_owner, seq=1,
                                            request_key="w-01939f6c-8a10-7c3e-9b1a-4d5e6f708192", revision=1,
                                            input_json={"message": "A saved question", "context": {"product_truth": "not exported"}}))
                    await db.flush()
                    db.add(WorkspaceResultSnapshot(id=uuid4(), assistant_id=uuid4(), request_id=request_id,
                                                   thread_id=thread_id, seq=2, state="completed", kind=kind,
                                                   schema_version=schema, writer_version="workspace.v1",
                                                   payload=reply, payload_hash=workspace_results.canonical_hash(reply)))
                async with mvp_database.begin() as writer:
                    await writer.execute(select(WorkspaceThread.id).where(WorkspaceThread.id == thread_id).with_for_update())
                    latest = await asyncio.wait_for(bot.get(bot_messages, headers=bot_headers, params={"limit": 1}), 3)
                assert latest.status_code == 200, latest.text
                assert latest.headers["Cache-Control"] == "private, no-store"
                assert latest.json()["items"] == [
                    {"seq": 2, "role": "assistant", "text": web_shared_history.saved_reply(snapshot), "result_kind": kind, "source_channel": "web"},
                ]
                older = await bot.get(bot_messages, headers=bot_headers,
                                      params={"before_seq": latest.json()["prev_before_seq"]})
                assert older.json()["items"] == [
                    {"seq": 1, "role": "user", "text": "A saved question", "result_kind": None, "source_channel": "web"},
                ]
                assert "not exported" not in older.text
                full = f"{BOT_COLLECTION}/{thread_id}/results?seq=2"
                first = (await bot.get(full, headers=bot_headers)).json()
                assert first == await call(web_shared_history.bot_result, actor, thread_id, 2, 1)
                pages = first["pages"]
                assert (pages > 1) == long_run
                parts = [(await bot.get(full + f"&page={n}", headers=bot_headers)).json()["text"]
                         for n in range(1, pages + 1)]
                assert "".join(parts) == web_shared_history.saved_reply(snapshot, full=True)
                if long_run:
                    assert "сокращён" in latest.text
                    assert "Только для пилота" in parts[-1]
                assert (await bot.get(full, headers=foreign_headers)).status_code == 404
                assert (await bot.get(full + f"&page={pages + 1}", headers=bot_headers)).status_code == 404

                async with mvp_database.begin() as unlink:
                    await unlink.execute(select(User.id).where(User.id == web_owner).with_for_update())
                    busy = await asyncio.wait_for(browser.get(target), 3)
                    assert busy.json()["code"] == "request_conflict"
                assert (await browser.delete(target)).status_code == 204
                assert (await bot.get(full, headers=bot_headers)).status_code == 404
                assert (await bot.get(bot_messages, headers=bot_headers)).status_code == 404
                assert (await browser.put(target)).status_code == 200
                await call(links.unlink, session.id, PASSWORD)
                assert (await bot.get(bot_messages, headers=bot_headers)).status_code == 404
                assert (await browser.get(target)).status_code == 401
                next_grant = await call(email_auth.login, address, PASSWORD, None)
                next_session = await call(web_auth.authenticate, next_grant.secret)
                await browser_session(browser, next_grant.secret)
                assert await link_accounts(next_session) != first_link
                assert (await browser.get(target)).json()["active"] is False
                assert (await bot.get(bot_messages, headers=bot_headers)).status_code == 404
                persisted = await browser.get(messages)
                assert persisted.status_code == 200, persisted.text
                assert [row["seq"] for row in persisted.json()["items"]] == [1, 2]
                async with mvp_database() as db:
                    assert await db.scalar(select(func.count()).select_from(WorkspaceResultSnapshot)
                                           .where(WorkspaceResultSnapshot.thread_id == thread_id)) == 1
                no_generation.assert_not_called()
        finally:
            async with mvp_database.begin() as db:
                audit = select(AccountLink.id).where(AccountLink.email_user_id == web_owner)
                await db.execute(delete(EmailAuthProof).where(EmailAuthProof.email == address))
                await db.execute(delete(ActiveAccountLink).where(ActiveAccountLink.link_id.in_(audit)))
                await db.execute(delete(AccountLink).where(AccountLink.id.in_(audit)))
                await db.execute(delete(AccountLinkChallenge).where(AccountLinkChallenge.telegram_user_id.in_(owners)))
                await db.execute(delete(User).where(User.id.in_(owners)))

    asyncio.run(run())
