"""Run as python -m tests.wave1112_acceptance from a clean checkout with local Docker images.

Use fresh loopback-only stores, strict settings, an isolated journal and a new
Python process per phase. The only model double is the HTTP transport.
"""
import asyncio
import base64
from collections import Counter
import io
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import time
from uuid import uuid4

import httpx
from PIL import Image
from sqlalchemy import select


ORIGIN = "https://browser.test"
EDIT = ("Сократи текст, сохрани основные мысли и факты. Верни только готовый к вставке текст в Markdown, "
        "без комментариев и без обрамления блоком кода.\n\nТекст для редактирования\n\n")
DRAFT = "Проведём пробный запуск, чтобы проверить интерес клиник. Контакт admin@example.test."
EDITED = "Проверим интерес клиник пробным запуском."
ANSWER = "Начните с пилота. Отслеживайте целевые обращения."
CHECK = "Проверьте качество заявок."
POSTS = []
ANSWERS = []


def isolated_pair():
    def docker(*args):
        return subprocess.check_output(["docker", *args], text=True,
                                       env=dict(os.environ, POSTGRES_PASSWORD=db_password)).strip()

    owned = []

    def store(port, image, *flags):
        cid = docker("run", "--pull", "never", "--rm", "-d", "-p", f"127.0.0.1::{port}", *flags, image)
        owned.append(cid)
        return int(docker("port", cid, str(port)).split(":")[-1])

    db_password = secrets.token_urlsafe(32)
    with tempfile.TemporaryDirectory() as root:
        try:
            pg = store(5432, "postgres:15", "--tmpfs", "/var/lib/postgresql/data",
                       "-e", "POSTGRES_DB=smm_mvp_test_w1112", "-e", "POSTGRES_PASSWORD")
            redis = store(6379, "redis:7-alpine")
            for _ in range(60):
                if subprocess.call(["docker", "exec", owned[0], "pg_isready", "-h", "127.0.0.1", "-U", "postgres"]) == 0:
                    break
                time.sleep(.5)
            else:
                raise RuntimeError("Disposable database did not start")
            clean = {k: v for k, v in os.environ.items() if k.upper() in {
                "SYSTEMROOT", "PATH", "HOME", "TEMP", "TMP", "WINDIR", "USERPROFILE", "LANG"}}
            # Opaque in-process entropy to exercise production startup validators.
            # No provider credential is read. The transport discards Authorization.
            private = {field: secrets.token_urlsafe(32) for field in (
                "OPENAI_API_KEY", "BOT_BACKEND_TOKEN", "BOT_DELIVERY_TOKEN", "BOT_IDENTITY_TOKEN",
                "TELEGRAM_BOT_TOKEN", "WEB_CSRF_SECRET", "WEB_AUTH_RATE_LIMIT_SECRET",
                "WEB_EMAIL_OUTBOX_KEY", "ACCOUNT_PASSWORD")}
            private["POSTGRES_PASSWORD"] = db_password
            for phase in ("first", "resume", "reopen"):
                child = subprocess.run(
                    [sys.executable, "-X", "utf8", "-m", "tests.wave1112_acceptance"],
                    env={**clean, **private, "W1112_CHILD": json.dumps([phase, root, pg, redis])},
                    capture_output=True, encoding="utf-8", timeout=180,
                )
                logs = child.stdout + child.stderr
                if any(secret in logs for secret in (*private.values(), "admin@example.test", DRAFT)):
                    raise RuntimeError("Sensitive value found in child output")
                if child.returncode:
                    raise RuntimeError(f"{phase} failed\n" + "\n".join(logs.splitlines()[-14:]))
                print(next(line for line in child.stdout.splitlines() if line.startswith(phase + " cumulative")))
        finally:
            for cid in owned:
                docker("stop", "-t", "1", cid)


def audit(event, args):
    if event == "socket.connect" and args[1][0] != "127.0.0.1":
        raise RuntimeError("Non-loopback connection denied")


async def adapter(_transport, request):
    request.headers.pop("authorization", None)
    from app.llm import spend_journal as j
    from app.marketing_copilot.contracts import IntentKind
    from tests.test_copilot_application import intent_model
    from tests.test_virtual_cmo_graph_contract import StrategyContractProvider

    assert request.method == "POST" and request.url.host == "api.openai.com"
    body = json.loads(request.content)
    assert "admin@example.test" not in request.content.decode()
    (call, row), = [(k, row) for k, row in j.inspect(AUTH).items() if row["state"] == "dispatching"]
    assert row["wire"] == j.digest(body)
    POSTS.append(call)
    stage = row["stage"]
    if stage == "image":
        assert request.url.path == "/v1/images/generations"
        png = io.BytesIO()
        Image.new("RGB", (4, 4), "blue").save(png, "PNG")
        return httpx.Response(200, json={"model": body["model"],
                                         "data": [{"b64_json": base64.b64encode(png.getvalue()).decode()}]})
    assert request.url.path == "/v1/responses" and body.get("store") is False
    text = body["input"][-1]["content"]
    if stage == "intent":
        kind = (IntentKind.MARKETING_STRATEGY if "Build a strategy" in text else
                IntentKind.LEAD_FUNNEL_CALCULATION if "CPL 500" in text else IntentKind.CONVERSATION)
        output = await intent_model(kind)()
    elif stage == "facts":
        output = json.dumps({"facts": {}, "conflicts": []})
    elif stage == "summary":
        output = json.dumps({"summary": "Обсудили маркетинг в северном округе."})
    elif stage == "answer":
        wire = json.loads(text.removeprefix("INPUT_JSON:\n"))
        ANSWERS.append(wire)
        if "document_text" in wire:
            output = json.dumps({"reply": EDITED})
        else:
            output = json.dumps({"reply": ANSWER, "actions": [], "follow_up_question": None})
    elif stage == "qc":
        output = text
    elif stage.startswith("module."):
        output = StrategyContractProvider()(request).json()["output_text"]
    elif stage == "mentor":
        output = json.dumps({"focus": "verification", "blocks": [{"text": CHECK, "evidence_id": None}]})
    elif stage == "brief":
        output = json.dumps({"mode": "simple", "background_prompt": "Blue sky"})
    else:
        raise AssertionError(stage)
    return httpx.Response(200, json={"status": "completed", "model": body["model"], "output_text": output,
                                     "usage": {"input_tokens": 20, "output_tokens": 5}})


def key():
    value = str(uuid4())
    return "w-" + value[:14] + "7" + value[15:]


async def request(client, method, path, status=200, **kwargs):
    response = await client.request(method, path, **kwargs)
    assert response.status_code == status, (method, path.split("/")[2], response.status_code, status)
    return response.json() if status != 204 else None


async def call(fn, *args, **kwargs):
    from app.db import AsyncSessionLocal
    async with AsyncSessionLocal.begin() as db:
        return await fn(db, *args, **kwargs)


async def account(browser, name, first, *, link=False):
    from app.db import AsyncSessionLocal
    from app.models import OrganizationEntitlement, Project, ProjectBrand, User
    from app.services import account_linking as links, email_auth, web_auth, web_billing
    from app.web_security import SESSION

    email = f"{name.lower()}@example.test"
    password = os.environ["ACCOUNT_PASSWORD"] + name
    if first:
        proof = await call(email_auth.start_registration, email, name, name)
        grant = await call(email_auth.register, proof.token, name, password, None)
    else:
        grant = await call(email_auth.login, email, password, None)
    session = await call(web_auth.authenticate, grant.secret)
    uid = session.user_id
    async with AsyncSessionLocal.begin() as db:
        project = await db.scalar(select(Project).where(Project.default_for_user == uid))
        if first:
            db.add(OrganizationEntitlement(org_id=project.org_id, require_member_beta=True))
            await web_billing.grant_member_beta(db, project.org_id, uid)
            brand = await db.get(ProjectBrand, project.id)
            brand.brand_name = name
            brand.product_description = "Appointment scheduling software"
            if link:
                db.add(User(telegram_id=10101, first_name="Linked"))
    if first and link:
        challenge = await call(links.start_email, session.id, password)
        await call(links.prove_telegram, challenge.secret, 10101)
        await call(links.preview, challenge.secret, session.id)
        await call(links.confirm, challenge.secret, session.id, confirmed=True)
    browser.headers["Origin"] = ORIGIN
    browser.cookies.set(SESSION, grant.secret, domain="browser.test", path="/")
    browser.headers["X-CSRF-Token"] = (await request(browser, "GET", "/v2/auth/csrf"))["csrf_token"]
    features = (await request(browser, "GET", "/v2/me"))["features"]
    assert all(features[k] for k in ("web_chat", "documents", "mentor", "copilot_requests",
                                     "telegram_thread_continuation"))
    return f"/v2/projects/{project.id}"


async def send(owner, thread, text, **kwargs):
    payload = {"message": text, "request_key": key(), "revision": 1, **kwargs}
    queued = "image" in kwargs or "context" in kwargs
    from app.db import AsyncSessionLocal
    from app.main import app
    from app.services.workspace_queue import WorkspaceWorker

    receipt = await request(owner, "POST", thread + "/messages", 202, json=payload)
    if "image" not in kwargs:
        assert receipt["state"] == "queued" and receipt["next_action"] == "poll"
        assert await WorkspaceWorker(AsyncSessionLocal, app.state.copilot_api).once()
        receipt = await request(owner, "GET", thread + "/requests/" + payload["request_key"])
    assert receipt["state"] == ("running" if queued else "completed"), receipt["state"]
    return receipt, payload


async def thread_path(browser, project):
    response = await request(browser, "POST", project + "/threads", 201, json={"kind": "copilot"})
    return "/v2/threads/" + response["id"]



async def native_origin(owner, peer, bot, project):
    from app.config import settings

    headers = {"Authorization": f"Bearer {settings.bot_token('actor')}", "X-Telegram-User-ID": "10101"}
    body = {"request_key": "tg:10101:10101:7400", "context_version": 0, "user_id": "tg:10101",
            "text": "Как измерить эффективность маркетинга в северном округе?"}
    native = await request(bot, "POST", "/chat/message", json=body, headers=headers)
    assert native["reply"] == ANSWER
    count = len(POSTS)
    assert (await request(bot, "POST", "/chat/message", json=body, headers=headers)) == native
    source = project + "/telegram-origin"
    bind = {"source_public_id": "c:0", "confirm": True}
    await request(peer, "POST", source, 404, json=bind)
    attached = await request(owner, "POST", source, json=bind)
    thread = "/v2/threads/" + attached["id"]
    prefix = await request(owner, "GET", thread + "/telegram-origin")
    assert [item["text"] for item in prefix["items"]] == [body["text"], ANSWER]
    assert len(POSTS) == count
    await send(owner, thread, "Продолжи нативный ответ.")
    assert "северном округе" in json.dumps(ANSWERS[-1]["last_messages"], ensure_ascii=False)
    await request(owner, "DELETE", thread + "/telegram-continuation", 204)
    await request(owner, "GET", thread + "/telegram-origin", 404)


async def shared_history(owner, peer, bot, thread):
    from app.config import settings

    share = thread + "/telegram-continuation"
    linked = "/internal/identity/linked-web-threads/" + thread.split("/")[-1] + "/messages"
    headers = {"Authorization": f"Bearer {settings.bot_token('identity')}", "X-Telegram-User-ID": "10101"}
    body = {"telegram_message_id": 7501, "text": "Расскажи о пилоте. Проверка ТГ."}
    count = len(POSTS)
    await request(owner, "PUT", thread + "/telegram-share")
    assert (await request(owner, "PUT", share))["active"]
    await request(bot, "POST", linked, 404, json=body, headers={**headers, "X-Telegram-User-ID": "20202"})
    await request(bot, "POST", linked, 403, json={"telegram_message_id": 7502, "text": EDIT + DRAFT}, headers=headers)
    await request(peer, "GET", thread + "/messages", 404)
    assert len(POSTS) == count
    accepted = await request(bot, "POST", linked, json=body, headers=headers)
    assert accepted["state"] == "completed", accepted["state"]
    assert "стартовый" in json.dumps(ANSWERS[-1]["last_messages"], ensure_ascii=False)
    count = len(POSTS)
    assert (await request(bot, "POST", linked, json=body, headers=headers)) == accepted
    assert (await request(bot, "GET", linked + "/" + accepted["message_id"], headers=headers)) == accepted
    turns = (await request(owner, "GET", thread + "/messages"))["items"]
    assert turns[-1]["source_channel"] == "telegram" and len(POSTS) == count
    await send(owner, thread, "Продолжи ответ из Telegram.")
    assert "Проверка ТГ" in json.dumps(ANSWERS[-1]["last_messages"], ensure_ascii=False)
    await request(owner, "DELETE", share, 204)
    await request(bot, "POST", linked, 404, json=body, headers=headers)
    await send(owner, thread, "Как определить успех?")
    assert "Проверка ТГ" not in json.dumps(ANSWERS[-1], ensure_ascii=False)


async def complete(owner, peer, project, thread, state):
    from app.db import AsyncSessionLocal
    from app.main import app
    from app.models import MarketingRun
    from app.marketing_copilot.execution_store import WORKSPACE_RECEIPT
    from tests.test_copilot_api_postgresql import CONTEXT
    from tests.test_strategy_builder_postgresql import drain

    numeric, _ = await send(owner, thread, "Рассчитай лиды при бюджете 10000 и CPL 500")
    result = numeric["assistant_message"]["result"]
    assert result["presentation"]["payload"]["calculation"]["outputs"]["leads"] == "20"
    state["number"] = "/v2/messages/" + result["message_id"] + "/result"
    listing = project + "/documents"
    document = await request(owner, "POST", listing, 201, json={"title": "План", "markdown": DRAFT},
                             headers={"Idempotency-Key": str(uuid4())})
    doc = state["document"] = "/v2/documents/" + document["id"]
    await request(peer, "GET", doc + "/versions/1", 404)
    count = len(POSTS)
    edited, _ = await send(owner, thread, EDIT + document["markdown"])
    assert len(POSTS) == count + 1 and "[скрыто]" in ANSWERS[-1]["document_text"]
    reply = edited["assistant_message"]["result"]["presentation"]["payload"]["reply"]
    assert reply == EDITED and "last_messages" not in ANSWERS[-1]
    assert (await request(owner, "GET", doc))["markdown"] == DRAFT
    version = await request(owner, "PUT", doc, json={"expected_version": 1, "title": "План", "markdown": reply})
    assert version["version"] == 2

    queued, body = await send(owner, thread, "Build a strategy", context=CONTEXT)
    key_path = thread + "/requests/" + body["request_key"]
    async with AsyncSessionLocal() as db:
        rid = await db.scalar(select(MarketingRun.run_id).where(
            MarketingRun.input_json["workspace_scope"]["request_key"].astext == body["request_key"],
            MarketingRun.workflow_type != WORKSPACE_RECEIPT))
    assert rid and queued["next_action"] == "poll"
    await drain(app.state.copilot_api.copilot.graph_service, AsyncSessionLocal, rid)
    completed = await request(owner, "GET", key_path)
    assert completed["state"] == "completed", completed["state"]
    result = completed["assistant_message"]["result"]
    assert result["result_kind"] == "RUN"
    message = "/v2/messages/" + result["message_id"]
    state["strategy"] = message + "/result"
    mentor = message + "/mentor"
    explanation = await request(owner, "POST", mentor)
    assert explanation["can_ask"] and len(explanation["explanation"]["sections"]) == 8
    question = {"request_key": key(), "question": "Как проверить гипотезу?"}
    questions = mentor + "/questions"
    answer = await request(owner, "POST", questions, json=question)
    assert CHECK in json.dumps(answer["answer"], ensure_ascii=False)
    count = len(POSTS)
    assert (await request(owner, "POST", questions, json=question)) == answer and count == len(POSTS)
    state["mentor"] = questions + "/" + question["request_key"]
    image, body = await send(owner, thread, "Голубое небо", image={"variants": 1})
    state["image"] = "/v2/messages/" + image["user_message"]["id"]
    state["image_key"] = thread + "/requests/" + body["request_key"]


async def reopen(owner, peer, state):
    from app.worker import MarketingWorker
    from app.workflows.executors import MarketingExecutors
    from app.workflows.service import MarketingWorkflowService
    from app.workflows.queue import RedisWakeups

    queue = RedisWakeups()
    assert await queue.wait()  # Discard the wakeup. Only PostgreSQL retains the job.
    await queue.close()
    assert await MarketingWorker(MarketingWorkflowService(), MarketingExecutors()).once()
    assert (await request(owner, "GET", state["image_key"]))["state"] == "completed"
    count = len(POSTS)
    image = state["image"]
    saved = await request(owner, "GET", image + "/result")
    artifact = image + "/artifacts/" + saved["presentation"]["payload"]["artifact_ids"][0]
    png = await owner.get(artifact)
    assert png.status_code == 200 and png.headers["cache-control"] == "private, no-store"
    with Image.open(io.BytesIO(png.content)) as loaded:
        assert loaded.format == "PNG"
        loaded.verify()
    assert (await owner.get(artifact)).content == png.content
    await request(peer, "GET", artifact, 404)
    for name in ("strategy", "mentor", "number", "document", "dialogue"):
        path = state[name]
        data = await request(owner, "GET", path)
        assert data == await request(owner, "GET", path)
        await request(peer, "GET", path, 404)
    assert (await request(owner, "GET", state["document"] + "/versions/1"))["markdown"] == DRAFT
    assert (await request(owner, "GET", state["document"]))["markdown"] == EDITED
    assert len(POSTS) == count


async def exercise(phase, state):
    from app.config import settings
    from app.db import AsyncSessionLocal
    from app.llm import spend_journal as j
    from app.main import app
    from app.models import ProviderSpendBudget, ProviderSpendReservation, WorkspaceProviderUsage
    from tests.test_web_session_http import client

    if phase == "first":
        async with AsyncSessionLocal.begin() as db:
            budget = await db.get(ProviderSpendBudget, 1)
            assert budget.limit_microusd == budget.held_microusd == budget.charged_microusd == 0
            budget.limit_microusd = 50_000_000
            budget.blocked = False
    assert settings.DEPLOYMENT_ENV == "production" and settings.COPILOT_MENTOR_STRUCTURED_GROUNDING_ENABLED
    assert not settings.WEB_WORKSPACE_LIVE_SYNTHETIC_STAGING
    assert not settings.WEB_WORKSPACE_SYNTHETIC_CONVERSATION_ENABLED
    async with app.router.lifespan_context(app), client() as owner, client() as peer, client() as bot:
        project = await account(owner, "Clinic", phase == "first", link=True)
        other = await account(peer, "Coffee", phase == "first")
        if phase == "first":
            thread = state["thread"] = await thread_path(owner, project)
            await send(peer, await thread_path(peer, other), "Где купить кофе?")
            assert not ANSWERS[-1]["last_messages"]
            count = len(POSTS)
            payload = {"message": "Как оценить стартовый пилот?", "request_key": key(), "revision": 1}
            state["dialogue"] = thread + "/requests/" + payload["request_key"]
            accepted = await request(owner, "POST", thread + "/messages", 202, json=payload)
            assert accepted["state"] == "queued" and len(POSTS) == count
            state["pending_id"] = accepted["user_message"]["id"]
            # Exit with no poll or worker. Lose all hints in this disposable Redis DB.
            from redis.asyncio import Redis
            async with Redis.from_url(settings.REDIS_URL) as hints:
                await hints.flushdb()
        elif phase == "resume":
            from app.services.workspace_queue import WorkspaceWorker
            thread = state["thread"]
            worker = WorkspaceWorker(AsyncSessionLocal, app.state.copilot_api)
            assert await worker.once()
            assert not await worker.once(state["pending_id"])
            first = await request(owner, "GET", state["dialogue"])
            assert first["user_message"]["id"] == state["pending_id"]
            assert first["assistant_message"]["result"]["result_kind"] == "CHAT_REPLY"
            assert not ANSWERS[-1]["last_messages"]
            await send(owner, thread, "Продолжи предыдущий ответ")
            history = json.dumps(ANSWERS[-1]["last_messages"], ensure_ascii=False)
            assert "стартовый" in history and ANSWER in history and "кофе" not in history
            await native_origin(owner, peer, bot, project)
            await shared_history(owner, peer, bot, thread)
            await complete(owner, peer, project, thread, state)
        else:
            await reopen(owner, peer, state)

    calls = j.inspect(AUTH)
    state.setdefault("posts", []).extend(POSTS)
    assert state["posts"] == list(calls) and all(c["state"] == "confirmed" for c in calls.values())
    async with AsyncSessionLocal() as db:
        sql = {row.call_id.hex: row for row in await db.scalars(select(ProviderSpendReservation))}
        usage = {row.call_id: row for row in await db.scalars(select(WorkspaceProviderUsage))}
        budget = await db.get(ProviderSpendBudget, 1)
        assert calls.keys() == sql.keys()
        assert {k for k, row in calls.items() if row["policy"] != "telegram"} == usage.keys()
        assert all(u.http_status == 200 and u.finished_at for u in usage.values())
        assert not budget.held_microusd and not budget.blocked
        assert all(sql[c].charged_microusd == (25 if row["kind"] == "text" else 3000)
                   and sql[c].max_microusd <= row["maximum"]
                   for c, row in calls.items())
        assert sum(r.charged_microusd for r in sql.values()) == budget.charged_microusd
        print(phase, "cumulative mock POSTs", len(calls), Counter(c["stage"] for c in calls.values()),
              "usage", len(usage), Counter(u.origin_channel for u in usage.values()),
              "charged", budget.charged_microusd, "held", budget.held_microusd,
              "journal maximum", sum(c["maximum"] for c in calls.values()))



def configure(phase, root, pg, redis):
    global AUTH
    from alembic import command
    from alembic.config import Config

    sys.addaudithook(audit)
    httpx.AsyncHTTPTransport.handle_async_request = adapter
    os.environ.update(
        DATABASE_URL=f"postgresql+asyncpg://postgres:{os.environ['POSTGRES_PASSWORD']}@127.0.0.1:{int(pg)}/smm_mvp_test_w1112",
        REDIS_URL=f"redis://127.0.0.1:{int(redis)}/15", DEPLOYMENT_ENV="production", WEB_APP_ORIGIN=ORIGIN,
        IMAGE_STORAGE_PATH=str(root / "images"), COPILOT_EXPERIMENTS_ENABLED="false",
        BOT_SCOPED_AUTH_REQUIRED="true", PROVIDER_SPEND_GUARD_ENABLED="true",
        PROVIDER_TEXT_RATES_MICROUSD_PER_MILLION='{"gpt-6-luna":[1000000,1000000]}',
        PROVIDER_IMAGE_MAX_POST_MICROUSD='{"gpt-image-2.5-flare":3000}',
    )
    for feature in ("API", "WORKSPACE", "WORKSPACE_AUTHENTICATED_DIALOGUE", "WORKSPACE_IMAGES", "DOCUMENTS",
                    "EMAIL_AUTH", "ACCOUNT_LINKING", "SHARED_HISTORY", "SHARED_HISTORY_WRITES", "USAGE",
                    "TELEGRAM_ORIGIN_BRIDGE"):
        os.environ[f"WEB_{feature}_ENABLED"] = "true"
    from app.config import settings
    from app.llm import spend_journal as j

    state_file = root / "state.json"
    if phase == "first":
        command.upgrade(Config("alembic.ini"), "head")
        text = ["text", settings.DEFAULT_TEXT_MODEL_HARD, 1, 1_000_000]
        stages = {s: text for s in ("intent", "answer", "qc", "module.POSITIONING", "module.VIRTUAL_CMO", "brief")}
        stages["image"] = ["image", settings.DEFAULT_IMAGE_MODEL, 1, 3000]
        AUTH = j.provision(root / "authority", {
            "series": j.digest(uuid4().hex), "pricing": j.pricing(), "total": [50, 1, 50_000_000],
            "policies": {"workspace": {"limit": [3, 1, 4_000_000], "stages": stages},
                         "telegram": {"limit": [4, 0, 4_000_000],
                                      "stages": {s: text for s in ("facts", "summary", "answer", "qc")}},
                         "mentor": {"limit": [1, 0, 1_000_000], "stages": {"mentor": text}}},
        })
        state = {"pin": AUTH.pin}
    else:
        state = json.loads(state_file.read_text())
        AUTH = j.Authority(str(root / "authority"), state["pin"], 1)
    settings.PROVIDER_JOURNAL_PATH = AUTH.path
    settings.PROVIDER_JOURNAL_PIN = AUTH.pin
    settings.PROVIDER_RECOVERY_EPOCH = 1
    asyncio.run(exercise(phase, state))
    state_file.write_text(json.dumps(state))


if __name__ == "__main__":
    if Path(".env").exists() or not __debug__:
        raise RuntimeError("Requires assertions and an isolated checkout without .env")
    if child := os.environ.pop("W1112_CHILD", None):
        phase, root, pg, redis = json.loads(child)
        configure(phase, Path(root), pg, redis)
    else:
        isolated_pair()
