"""Run the protected Telegram transport through the same Copilot service as Web."""

import asyncio
import json
import os
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from pydantic import SecretStr
from redis.asyncio import Redis
from sqlalchemy import delete, select

from app.config import settings
from app.db import get_session
from app.llm import usage_observer
from app.main import app
from app.marketing_copilot.contracts import IntentKind
from app.marketing_copilot.production import build_production_copilot_api
from app.models import AccountLink, AccountLinkChallenge, ActiveAccountLink, Conversation, EmailAuthProof, MarketingRun
from app.models import Message, OrganizationEntitlement, Project, ProjectBrand, User, WorkspaceProviderUsage
from app.services import account_linking as links, assistant_core, email_auth, qc_shortener, web_auth, web_billing
from app.web_security import SESSION
from app.workflows.queue import GRAPH_WAKEUP_KEY, RedisWakeups
from tests.postgresql_support import mvp_database
from tests.test_copilot_application import intent_model
from tests.test_module_executors import analyzer
from tests.test_web_session_http import ORIGIN, client, configured


PASSWORD = "fixture delegated password"
BROWSER_PROOF = "fixture verified browser"
BOT_TOKEN = "private W3 fake bot HTTP token"


@pytest.mark.parametrize("origin", ["web", "telegram"])
def test_bot_continues_web_dialogue_with_durable_identity_and_revoked_delivery(mvp_database, configured, monkeypatch, origin):
    monkeypatch.setattr(settings, "WEB_TELEGRAM_ORIGIN_BRIDGE_ENABLED", origin == "telegram")
    redis_url = os.getenv("REDIS_TEST_URL")
    if not redis_url:
        pytest.skip("REDIS_TEST_URL is required for the current transport test")
    for flag in ("WEB_EMAIL_AUTH_ENABLED", "WEB_ACCOUNT_LINKING_ENABLED", "WEB_WORKSPACE_ENABLED",
                 "WEB_SHARED_HISTORY_ENABLED", "WEB_SHARED_HISTORY_WRITES_ENABLED",
                 "WEB_WORKSPACE_SYNTHETIC_CONVERSATION_ENABLED", "WEB_USAGE_ENABLED"):
        monkeypatch.setattr(settings, flag, True)
    monkeypatch.setattr(settings, "BOT_BACKEND_TOKEN", BOT_TOKEN)
    monkeypatch.setattr(settings, "WEB_AUTH_RATE_LIMIT_SECRET", SecretStr(uuid4().hex))
    monkeypatch.setattr(settings, "REDIS_URL", redis_url)
    monkeypatch.setattr(settings, "OPENAI_BASE_URL", "http://127.0.0.1:8090/v1")
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "w2-synthetic-offline")
    monkeypatch.setattr(settings, "DATABASE_URL", "postgresql+asyncpg://localhost/smm_mvp_test_w2_w3_continuation")

    async def dependency_db():
        async with mvp_database() as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_session, dependency_db)

    async def run():
        queue = RedisWakeups(Redis.from_url(redis_url, decode_responses=True), key=GRAPH_WAKEUP_KEY)
        entered, release = asyncio.Event(), asyncio.Event()
        attempts = []

        async def fake_provider(*, messages, **options):
            prompt = messages[-1]["content"].removeprefix("INPUT_JSON:\n")
            wire = json.loads(prompt)
            if "last_user_message" not in wire:
                return json.dumps(wire), {}
            attempts.append(wire)
            call_id = uuid4().hex
            assert await usage_observer.started(call_id, "text", "fixture-requested")
            if "Заблокированный" in wire["last_user_message"]:
                entered.set()
                await release.wait()
            reply = "Сохранённый ответ. Запустите проверку пилота."
            await usage_observer.finished(call_id, 200, {"model": "fixture-actual", "usage": {"input_tokens": 9}},
                                          sent=True, outcome="success")
            return json.dumps({"reply": reply, "follow_up_question": None, "actions": []}), {}

        monkeypatch.setattr(assistant_core, "openai_chat", fake_provider)
        monkeypatch.setattr(qc_shortener, "openai_chat", fake_provider)
        interpret = AsyncMock(side_effect=intent_model(IntentKind.CONVERSATION))
        api = build_production_copilot_api(sessions=mvp_database, queue=queue, intent_model=interpret, analyzer=analyzer())
        monkeypatch.setitem(app.state._state, "copilot_api", api)

        async def call(fn, *args, **kwargs):
            async with mvp_database.begin() as db:
                return await fn(db, *args, **kwargs)

        email = f"w3-http-{uuid4().hex}@example.test"
        actor, foreign_actor = [uuid4().int >> 80 for _ in range(2)]
        proof = await call(email_auth.start_registration, email, "Workspace owner", BROWSER_PROOF)
        web_grant = await call(email_auth.register, proof.token, BROWSER_PROOF, PASSWORD, None)
        session = await call(web_auth.authenticate, web_grant.secret)
        web_owner = session.user_id
        async with mvp_database.begin() as db:
            user = User(telegram_id=actor, first_name="Actual Telegram author")
            db.add(user)
            await db.flush()
            telegram_author = user.id
            project = await db.scalar(select(Project).where(Project.default_for_user == web_owner))
            project_id = project.id
            org_id = project.org_id
            db.add(OrganizationEntitlement(org_id=org_id, require_member_beta=True))
            await web_billing.grant_member_beta(db, org_id, web_owner)
            assert not await web_billing.has_member_beta(db, org_id, telegram_author)
            brand = await db.get(ProjectBrand, project_id)
            brand.product_description = "A verified scheduling product"
            source_id = f"tg:{actor}:new:11"
            if origin == "telegram":
                db.add(Conversation(user_id=source_id))
                await db.flush()
                db.add_all([
                    Message(user_id=source_id, role="user", text="Исходный Telegram-якорь"),
                    Message(user_id=source_id, role="assistant", text="Исторический ответ Telegram"),
                ])
        owners = (web_owner, telegram_author)
        try:
            challenge = await call(links.start_email, session.id, PASSWORD)
            await call(links.prove_telegram, challenge.secret, actor)
            await call(links.preview, challenge.secret, session.id)
            await call(links.confirm, challenge.secret, session.id, confirmed=True)
            async with client() as browser, client() as bot:
                browser.headers["Origin"] = ORIGIN
                browser.cookies.set(SESSION, web_grant.secret, domain="browser.test", path="/")
                csrf = (await browser.get("/v2/auth/csrf")).json()["csrf_token"]
                browser.headers["X-CSRF-Token"] = csrf
                bot_headers = {"Authorization": f"Bearer {BOT_TOKEN}", "X-Telegram-User-ID": str(actor)}
                foreign_headers = {**bot_headers, "X-Telegram-User-ID": str(foreign_actor)}
                if origin == "telegram":
                    assert (await browser.get("/v2/me")).json()["features"]["telegram_origin_continuation"] is True
                    source = f"/v2/projects/{project_id}/telegram-origin"
                    eligibility = await browser.get(source, params={"source_public_id": "c:11"})
                    assert eligibility.status_code == 200 and eligibility.json()["thread_id"] is None, eligibility.text
                    assert (await browser.post(source, json={"source_public_id": "c:11", "confirm": False})).status_code == 422
                    attach = await browser.post(source, json={"source_public_id": "c:11", "confirm": True})
                    assert attach.status_code == 200 and attach.json()["origin_channel"] == "telegram", attach.text
                    thread = attach.json()["id"]
                    assert (await browser.get(source, params={"source_public_id": "c:11"})).json()["thread_id"] == thread
                    thread_path = f"/v2/threads/{thread}"
                    assert (await browser.get(thread_path)).json()["origin_channel"] == "telegram"
                    prefix_path = f"{thread_path}/telegram-origin"
                    prefix = await browser.get(prefix_path)
                    assert prefix.json()["source_author"]["id"] == telegram_author != web_owner
                    assert len(prefix.json()["items"]) == 2 and not attempts
                    first = await browser.post(f"{thread_path}/messages", json={
                        "request_key": "w-01939f6c-8a10-7c3e-9b1a-4d5e6f708192", "revision": 1,
                        "message": "Продолжи нативный диалог из Web",
                    })
                    assert first.status_code == 200 and first.json()["state"] == "completed", first.text
                    assert "Исходный Telegram-якорь" in json.dumps(attempts[-1]["last_messages"], ensure_ascii=False)
                    bot_path = f"/internal/identity/linked-web-threads/{thread}"
                    bot_prefix = await bot.get(f"{bot_path}/telegram-origin", headers=bot_headers)
                    assert bot_prefix.json() == prefix.json()
                    continuation = await bot.post(f"{bot_path}/messages", headers=bot_headers,
                                                  json={"telegram_message_id": 7501, "text": "Продолжи ход из Telegram"})
                    assert continuation.status_code == 200 and continuation.json()["state"] == "completed", continuation.text
                    history = json.dumps(attempts[-1]["last_messages"], ensure_ascii=False)
                    assert "Продолжи нативный диалог из Web" in history and "Исходный Telegram-якорь" in history
                    exact = (await browser.get(f"{thread_path}/messages")).json()["items"]
                    assert len(exact) == 4 and exact[-2]["author"]["id"] == telegram_author
                    assert (await browser.delete(f"{thread_path}/telegram-continuation")).status_code == 204
                    assert (await browser.get(prefix_path)).status_code == 404
                    assert (await bot.get(f"{bot_path}/telegram-origin", headers=bot_headers)).status_code == 404
                    return
                made = await browser.post(f"/v2/projects/{project_id}/threads", json={"kind": "copilot"})
                assert made.status_code == 201, made.text
                thread = made.json()["id"]
                thread_path = f"/v2/threads/{thread}"
                web_messages = f"{thread_path}/messages"
                write_share = f"{thread_path}/telegram-continuation"
                bot_messages = f"/internal/identity/linked-web-threads/{thread}/messages"
                body = {"telegram_message_id": 7401, "text": "Продолжи историю из Telegram"}

                assert (await browser.get("/v2/me")).json()["features"]["telegram_thread_continuation"] is True
                assert (await browser.get(write_share)).json()["active"] is False
                assert (await browser.put(write_share)).json()["code"] == "telegram_identity_required"
                assert (await browser.put(f"{thread_path}/telegram-share")).status_code == 200
                assert (await browser.put(write_share)).json()["active"] is True
                assert (await bot.post(bot_messages, headers=foreign_headers, json=body)).status_code == 404
                assert (await bot.get(bot_messages, headers=bot_headers)).status_code == 200

                first = await browser.post(web_messages, json={"request_key": "w-01939f6c-8a10-7c3e-9b1a-4d5e6f708192",
                                                               "revision": 1, "message": "Первый Web-якорь"})
                assert first.status_code == 200 and first.json()["state"] == "completed", first.text
                assert attempts[-1]["last_messages"] == []
                accepted = await bot.post(bot_messages, headers=bot_headers, json=body)
                assert accepted.status_code == 200 and accepted.json()["state"] == "completed", accepted.text
                assert "Первый Web-якорь" in json.dumps(attempts[-1]["last_messages"], ensure_ascii=False)
                assert "Telegram" in attempts[-1]["last_user_message"]
                assert all(set(turn) == {"role", "text"} for turn in attempts[-1]["last_messages"])
                result_id = accepted.json()["message_id"]
                previous_count = len(attempts)
                assert (await bot.post(bot_messages, headers=bot_headers, json=body)).json() == accepted.json()
                assert (await bot.get(f"{bot_messages}/{result_id}", headers=bot_headers)).json() == accepted.json()
                assert len(attempts) == previous_count
                async with mvp_database() as db:
                    receipts = (await db.scalars(select(WorkspaceProviderUsage).where(
                        WorkspaceProviderUsage.org_id == org_id))).all()
                    assert {(row.user_id, row.origin_channel) for row in receipts} == {
                        (web_owner, "web"), (telegram_author, "telegram"),
                    }
                    assert all(row.actual_model == "fixture-actual" for row in receipts)
                    assert sum(row.input_tokens for row in receipts) == 18
                web_history = await browser.get(web_messages)
                assert web_history.status_code == 200, web_history.text
                turns = web_history.json()["items"]
                assert [turn["seq"] for turn in turns] == [1, 2, 3, 4]
                assert turns[2]["author"]["id"] == telegram_author != web_owner
                assert [turn["source_channel"] for turn in turns] == ["web", "web", "telegram", "telegram"]
                assert turns[3]["result"]["provenance"]["author_user_id"] == telegram_author
                private_history = await bot.get(bot_messages, headers=bot_headers)
                assert [turn["source_channel"] for turn in private_history.json()["items"]] == [
                    "web", "web", "telegram", "telegram",
                ]

                next_web = await browser.post(web_messages, json={"request_key": "w-01939f6c-8a11-7c3e-9b1a-4d5e6f708192",
                                                                  "revision": 1, "message": "Уточни общий Telegram-ответ"})
                assert next_web.status_code == 200 and next_web.json()["state"] == "completed", next_web.text
                assert "Продолжи историю из Telegram" in json.dumps(attempts[-1]["last_messages"], ensure_ascii=False)
                next_bot = await bot.post(bot_messages, headers=bot_headers,
                    json={"telegram_message_id": 7402, "text": "Продолжи уточнение из Web"})
                assert next_bot.status_code == 200, next_bot.text
                assert "Уточни общий Telegram-ответ" in json.dumps(attempts[-1]["last_messages"], ensure_ascii=False)

                changed = await bot.post(bot_messages, headers=bot_headers, json={**body, "text": "Changed payload"})
                assert changed.status_code == 409 and changed.json()["detail"] == "request_conflict"
                pending = asyncio.create_task(bot.post(bot_messages, headers=bot_headers,
                    json={"telegram_message_id": 7403, "text": "Заблокированный ответ во время выполнения"}))
                try:
                    try:
                        await asyncio.wait_for(entered.wait(), 10)
                    except TimeoutError:
                        assert not pending.done(), pending.result().text
                        raise
                    competing = await browser.post(web_messages, json={"request_key": "w-01939f6c-8a12-7c3e-9b1a-4d5e6f708192",
                                                                       "revision": 1, "message": "Одновременный Web запрос"})
                    assert competing.status_code == 409 and competing.json()["code"] == "thread_busy"
                    assert (await browser.delete(write_share)).status_code == 204
                finally:
                    release.set()
                    revoked = await asyncio.wait_for(pending, 10)
                assert revoked.status_code == 404, revoked.text
                assert (await bot.get(f"{bot_messages}/{result_id}", headers=bot_headers)).status_code == 404
                assert (await bot.get(bot_messages, headers=bot_headers)).status_code == 200
                later = await browser.get(web_messages)
                assert later.status_code == 200, later.text
                assert [turn["seq"] for turn in later.json()["items"]] == list(range(1, 10))
                assert later.json()["items"][-1]["state"] == "ambiguous"
                after_unshare = await browser.post(web_messages, json={
                    "request_key": "w-01939f6c-8a13-7c3e-9b1a-4d5e6f708192", "revision": 1, "message": "Продолжи после отзыва",
                })
                assert after_unshare.status_code == 200, after_unshare.text
                history_message = json.dumps(attempts[-1]["last_messages"], ensure_ascii=False)
                assert "Первый Web-якорь" in history_message
                assert "Продолжи историю из Telegram" not in history_message
                assert "Уточни общий Telegram-ответ" not in history_message
        finally:
            async with mvp_database.begin() as db:
                audit = select(AccountLink.id).where(AccountLink.email_user_id == web_owner)
                await db.execute(delete(EmailAuthProof).where(EmailAuthProof.email == email))
                await db.execute(delete(ActiveAccountLink).where(ActiveAccountLink.link_id.in_(audit)))
                await db.execute(delete(AccountLink).where(AccountLink.id.in_(audit)))
                await db.execute(delete(AccountLinkChallenge).where(AccountLinkChallenge.telegram_user_id.in_(owners)))
                await db.execute(delete(MarketingRun).where(MarketingRun.user_id.in_(owners)))
                await db.execute(delete(User).where(User.id.in_(owners)))
                if origin == "telegram":
                    await db.execute(delete(Message).where(Message.user_id == source_id))
                    await db.execute(delete(Conversation).where(Conversation.user_id == source_id))
            await queue.client.aclose()

    asyncio.run(run())
