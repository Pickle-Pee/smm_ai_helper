import asyncio
import os
import uuid
from contextlib import closing
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError

from app.config import settings
from app.db import AsyncSessionLocal, get_session
from app.main import app
from app.marketing_copilot.contracts import IntentKind
from app.marketing_copilot.execution_store import ExecutionStore
from app.routers import images as images_router
from app.routers.web_email import EMAIL_ATTEMPT
from app.services.chat_service import ChatService
from app.marketing_copilot.mentor import COMPANION_TYPE, CaseMentorService
from app.models import (
    AccountLink, ActiveAccountLink, BrandProfile, Conversation, EmailAuthProof, ExternalIdentity,
    FirstTelegramAttachment, Job, LinkedTelegramBrandSelection, MarketingArtifact, MarketingRun, Message, Project,
    ProjectBrand, ProjectDiscussionTurn, ProjectSession, Task, TaskSessionRecord, User,
)
from app.orchestration_runtime.contracts import WORKFLOW_TYPE
from app.orchestration_runtime.worker import ModuleGraphWorker
from app.services import email_delivery, email_outbox, project_onboarding, web_auth
from app.services.task_finalization_service import TaskFinalizationService
from app.services.task_pipeline import TaskPipelineService
from app.web_security import SESSION
from tests.postgresql_support import mvp_database
from tests.test_recovery_read_postgresql import recovery_mode
from tests.test_copilot_api_postgresql import configured
from tests.test_module_executors import FakeModel

ORIGIN = "https://cabinet.test"
URL = "/v2/auth/email"
PASSWORD = "test fixture long password"
NEW_PASSWORD = "different fixture long password"


@pytest.fixture
def email_api(mvp_database, monkeypatch):
    redis = os.getenv("REDIS_TEST_URL")
    if not redis:
        pytest.skip("REDIS_TEST_URL required for the email HTTP security test")
    monkeypatch.setattr(settings, "REDIS_URL", redis)
    monkeypatch.setattr(settings, "WEB_API_ENABLED", True)
    monkeypatch.setattr(settings, "WEB_EMAIL_AUTH_ENABLED", True)
    monkeypatch.setattr(settings, "WEB_APP_ORIGIN", ORIGIN)
    monkeypatch.setattr(settings, "WEB_CSRF_SECRET", SecretStr(uuid.uuid4().hex))
    monkeypatch.setattr(settings, "WEB_AUTH_RATE_LIMIT_SECRET", SecretStr(uuid.uuid4().hex))
    monkeypatch.setattr(settings, "WEB_EMAIL_OUTBOX_KEY", SecretStr("24" * 32))
    monkeypatch.setitem(AsyncSessionLocal.kw, "bind", mvp_database.kw["bind"])
    sent = []
    monkeypatch.setattr(email_delivery, "configured", lambda: True)

    def send(delivery, *, before_data):
        assert before_data()
        sent.append(delivery)
        return email_delivery.Outcome.ACCEPTED

    async def wake(job_id):
        assert await email_outbox.EmailWorker(mvp_database).once(str(job_id))

    monkeypatch.setattr(email_delivery, "send", send)
    monkeypatch.setattr(email_outbox, "wake", wake)

    async def session():
        async with mvp_database() as db:
            yield db

    app.dependency_overrides[get_session] = session
    email = f"auth-http-{uuid.uuid4().hex}@example.test"
    try:
        yield email, sent
    finally:
        app.dependency_overrides.pop(get_session, None)

        async def cleanup():
            async with mvp_database.begin() as db:
                await db.execute(delete(EmailAuthProof).where(EmailAuthProof.email == email))
                owner = select(ExternalIdentity.user_id).where(ExternalIdentity.provider == "email", ExternalIdentity.subject == email)
                await db.execute(delete(User).where(User.id.in_(owner)))

        asyncio.run(cleanup())


def test_registration_login_and_recovery_keep_one_email_only_owner(email_api):
    email, sent = email_api
    registration = {"name": "Email-only owner", "email": email.upper(), "password": PASSWORD}
    with closing(TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})) as primary:
        response = primary.post(f"{URL}/register", json=registration)
        assert response.status_code == 202
        assert response.json() == {"schema_version": "web_api.v2"}
        assert "HttpOnly" in response.headers["Set-Cookie"]
        assert "Secure" in response.headers["Set-Cookie"]
        assert len(sent) == 1
        body = {"token": sent[0].token, "password": PASSWORD}

        with closing(TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})) as alternate:
            no_browser = alternate.post(f"{URL}/verify", json=body)
            assert no_browser.status_code == 401
            assert alternate.post(f"{URL}/login", json={"email": email, "password": PASSWORD}).status_code == 401

            confirmed = primary.post(f"{URL}/verify", json=body)
            assert confirmed.status_code == 200
            assert "Domain=" not in confirmed.headers["Set-Cookie"]
            assert primary.cookies.get(SESSION)
            me = confirmed.json()["me"]
            assert me["identities"][0]["provider"] == "email"
            assert me["memberships"][0]["role"] == "owner"
            assert primary.get("/v2/me").json()["user"]["id"] == me["user"]["id"]
            assert primary.post(f"{URL}/verify", json=body).status_code == 401

            live = alternate.post(f"{URL}/login", json={"email": email, "password": PASSWORD})
            assert live.status_code == 200
            assert live.json()["me"]["user"]["id"] == me["user"]["id"]
            assert alternate.cookies.get(SESSION) != primary.cookies.get(SESSION)
            denied = alternate.post(f"{URL}/change-password", json={"current_password": PASSWORD, "new_password": NEW_PASSWORD})
            assert denied.status_code == 403

            accepted = primary.post(f"{URL}/forgot-password", json={"email": email})
            assert accepted.status_code == 202
            assert alternate.post(f"{URL}/forgot-password", json={"email": email}).status_code == 202
            assert len(sent) == 2  # One verification and one reset across both browser requests.
            reset = {"token": sent[-1].token, "password": NEW_PASSWORD}
            assert primary.post(f"{URL}/reset-password", json=reset).status_code == 204
            assert alternate.post(f"{URL}/reset-password", json=reset).status_code == 401
            assert primary.get("/v2/me").status_code == 401
            assert alternate.get("/v2/me").status_code == 401
            assert primary.post(f"{URL}/login", json={"email": email, "password": PASSWORD}).status_code == 401
            logged_in = primary.post(f"{URL}/login", json={"email": email, "password": NEW_PASSWORD})
            assert logged_in.status_code == 200
            before = primary.cookies.get(SESSION)
            headers = {"X-CSRF-Token": logged_in.json()["csrf_token"]}
            wrong = primary.post(f"{URL}/change-password", headers=headers, json={
                "current_password": PASSWORD, "new_password": PASSWORD,
            })
            assert wrong.status_code == 403 and primary.get("/v2/me").status_code == 200
            changed = primary.post(f"{URL}/change-password", headers=headers, json={
                "current_password": NEW_PASSWORD, "new_password": PASSWORD,
            })
            assert changed.status_code == 200
            assert primary.cookies.get(SESSION) != before
            assert primary.get("/v2/me").json()["user"]["id"] == me["user"]["id"]


def test_origin_feature_flag_and_email_rate_limit(email_api, monkeypatch):
    email, sent = email_api
    registration = {"name": "Limited owner", "email": email, "password": PASSWORD}
    with closing(TestClient(app, base_url=ORIGIN)) as browser:
        denied = browser.post(f"{URL}/register", json=registration, headers={"Origin": "https://other.test"})
        assert denied.status_code == 403 and denied.json()["code"] == "csrf_failed"
        origin = {"Origin": ORIGIN}
        monkeypatch.setattr(settings, "WEB_EMAIL_AUTH_ENABLED", False)
        disabled = browser.post(f"{URL}/register", json=registration, headers=origin)
        assert disabled.status_code == 403 and disabled.json()["code"] == "feature_disabled"
        monkeypatch.setattr(settings, "WEB_EMAIL_AUTH_ENABLED", True)
        for _ in range(5):
            assert browser.post(f"{URL}/register", json=registration, headers=origin).status_code == 202
        limited = browser.post(f"{URL}/resend-verification", json=registration, headers=origin)
        assert limited.status_code == 429 and limited.json()["code"] == "rate_limited"
        assert int(limited.headers["Retry-After"]) > 0
        assert len(sent) == 1


def test_registration_resend_is_intentional_and_preserves_browser_binding(email_api):
    email, sent = email_api
    registration = {"name": "New owner", "email": email, "password": PASSWORD}
    with closing(TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})) as browser, closing(
        TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
    ) as separate:
        assert browser.post(f"{URL}/register", json=registration).status_code == 202
        assert browser.post(f"{URL}/register", json=registration).status_code == 202
        assert len(sent) == 1
        assert browser.post(f"{URL}/resend-verification", json=registration).status_code == 202
        assert len(sent) == 2 and sent[0].token != sent[1].token
        assert browser.post(f"{URL}/verify", json={"token": sent[0].token, "password": PASSWORD}).status_code == 401
        body = {"token": sent[1].token, "password": PASSWORD}
        assert separate.post(f"{URL}/verify", json=body).status_code == 401
        invalid = "short-fixture"
        rejected = browser.post(f"{URL}/verify", json=body | {"password": invalid})
        assert rejected.status_code == 422
        assert invalid not in rejected.text
        blocked = "1234567890123456"
        rejected = browser.post(f"{URL}/verify", json=body | {"password": blocked})
        assert rejected.status_code == 422
        assert rejected.json()["code"] == "weak_password"
        assert blocked not in rejected.text
        assert browser.post(f"{URL}/verify", json=body).status_code == 200


def test_email_proof_binding_and_parallel_use_through_api_prefix(email_api):
    email, sent = email_api
    registration = {"name": "Synthetic owner", "email": email, "password": PASSWORD}

    def browser():
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, root_path="/api"),
            base_url=ORIGIN + "/api/", headers={"Origin": ORIGIN},
        )

    async def run():
        async with browser() as first, browser() as second:
            assert (await first.post("v2/auth/email/register", json=registration)).status_code == 202
            assert (await second.post("v2/auth/email/register", json=registration)).status_code == 202
            assert first.cookies[EMAIL_ATTEMPT] != second.cookies[EMAIL_ATTEMPT]
            assert len(sent) == 2
            body = {"token": sent[0].token, "password": PASSWORD}
            mismatched = await second.post("v2/auth/email/verify", json=body)
            assert mismatched.status_code == 401
            assert mismatched.json()["code"] == "login_token_invalid"
            assert "set-cookie" not in mismatched.headers
            assert body["token"] not in mismatched.text

            cookie = {"Cookie": f"{EMAIL_ATTEMPT}={first.cookies[EMAIL_ATTEMPT]}"}
            results = await asyncio.gather(
                first.post("v2/auth/email/verify", json=body, headers=cookie),
                second.post("v2/auth/email/verify", json=body, headers=cookie),
            )
            assert sorted(result.status_code for result in results) == [200, 401]
            winner = first if results[0].status_code == 200 else second
            assert (await winner.get("v2/me")).status_code == 200
            assert (await winner.post("v2/auth/email/forgot-password", json={"email": email})).status_code == 202
            reset = {"token": sent[-1].token, "password": NEW_PASSWORD}
            resets = await asyncio.gather(
                first.post("v2/auth/email/reset-password", json=reset),
                second.post("v2/auth/email/reset-password", json=reset),
            )
            assert sorted(result.status_code for result in resets) == [204, 401]
            assert (await winner.get("v2/me")).status_code == 401
            assert (await winner.post("v2/auth/email/login", json={"email": email, "password": NEW_PASSWORD})).status_code == 200

    asyncio.run(run())


def test_telegram_link_http_preserves_boundaries_and_revokes_session(email_api, mvp_database, monkeypatch, tmp_path):
    email, sent = email_api
    actor = uuid.uuid4().int >> 80
    secret = "offline account link fixture"
    monkeypatch.setattr(settings, "BOT_BACKEND_TOKEN", secret)
    archive = "/v2/me/telegram-history"
    brand = "/v2/me/telegram-brand"
    brands = "/internal/identity/linked-web-brands"
    selection = "/internal/identity/linked-web-brand-selection"
    own_key, foreign_key = f"tg:{actor}", f"tg:{actor + 1}:new:1"
    graph_id = uuid.uuid4().hex + uuid.uuid4().hex
    companion_id = CaseMentorService.companion_id(graph_id)

    async def seed():
        async with mvp_database.begin() as db:
            telegram = User(telegram_id=actor, first_name="Owned Telegram")
            db.add_all([telegram, Conversation(user_id=own_key), Conversation(user_id=foreign_key)])
            await db.flush()
            task = Task(user_id=telegram.id, agent_type="strategy", task_description="Saved request",
                        result={"content": "Saved result", "private_data": "Must not be exported"}, status="done")
            db.add_all([
                Message(user_id=own_key, role="user", text="Owned archive message"),
                Message(user_id=own_key, role="system", text="Private system message"),
                Message(user_id=foreign_key, role="user", text="Foreign archive message"),
                BrandProfile(user_id=telegram.id, brand_name="Native Telegram brand", goals=["Owned goal"],
                             extra_json={"internal": "Private metadata"}),
                task,
                foreign_task := Task(agent_type="trends", task_description="Unowned request",
                                     result={"content": "Unowned result"}, status="done"),
            ])
            await project_onboarding.initialize(db, telegram.id)
            foreign_project = await db.scalar(select(Project.id).where(Project.default_for_user == telegram.id))
            discussion = ProjectSession(
                session_id=uuid.uuid4().hex, owner_id=telegram.id, public_id=f"t:{task.id}",
                source_type="task", source_id=str(task.id), title="Saved discussion", mode="project_chat",
            )
            db.add(discussion)
            db.add_all([
                MarketingRun(run_id=graph_id, workflow_type=WORKFLOW_TYPE, user_id=telegram.id, status="completed"),
                MarketingRun(run_id=companion_id, workflow_type=COMPANION_TYPE, user_id=telegram.id, status="completed",
                             input_json={"source_run_id": graph_id}),
            ])
            await db.flush()
            db.add_all([
                ProjectDiscussionTurn(turn_id=uuid.uuid4().hex, session_id=discussion.session_id, actor_id=actor,
                                      request_key="owned", fingerprint="f" * 64, status="completed",
                                      question="Original question", reply="Original reply"),
                ProjectDiscussionTurn(turn_id=uuid.uuid4().hex, session_id=discussion.session_id, actor_id=actor + 1,
                                      request_key="foreign", fingerprint="f" * 64, status="completed",
                                      question="Foreign question", reply="Foreign reply"),
                MarketingArtifact(run_id=companion_id, artifact_key="owned-mentor-turn",
                                  artifact_type="case_mentor_answer.v1", payload_json={
                    "request": {"question": "Mentor question", "request_key": "private-transport-id"},
                    "value": {"run_id": graph_id, "question": "Mentor question", "focus": "overview",
                              "paragraphs": ["Saved mentor reply"]},
                }),
            ])
            return telegram.id, foreign_project, task.id, foreign_task.id

    owner_id, foreign_project, task_id, foreign_task_id = asyncio.run(seed())

    async def fill_brand(web_owner):
        async with mvp_database.begin() as db:
            project_id = await db.scalar(select(Project.id).where(Project.default_for_user == web_owner))
            brand = await db.get(ProjectBrand, project_id)
            brand.product_description, brand.audience, brand.goals = "Product", "Audience", ["Goal"]
            return str(project_id), brand.version
    internal = "/internal/identity/account-link-issue"
    api = "/v2/account-links"
    bot_headers = {"Authorization": f"Bearer {secret}", "X-Telegram-User-ID": str(actor)}
    try:
        with closing(TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})) as browser:
            assert browser.post(internal, headers=bot_headers).status_code == 403
            assert browser.get(archive).json()["code"] == "feature_disabled"
            monkeypatch.setattr(settings, "WEB_ACCOUNT_LINKING_ENABLED", True)
            assert browser.post(internal, headers={"X-Telegram-User-ID": str(actor)}).status_code == 401
            invite = browser.post(internal, headers=bot_headers)
            assert invite.status_code == 200
            assert invite.headers["Cache-Control"] == "private, no-store"
            token = invite.json()["url"].split("#t=", 1)[1]
            assert browser.post(f"{URL}/register", json={"name": "Web owner", "email": email, "password": PASSWORD}).status_code == 202
            result = browser.post(f"{URL}/verify", json={"token": sent[-1].token, "password": PASSWORD})
            assert result.status_code == 200
            assert browser.get(f"{api}/status").json()["linked"] is False
            assert browser.get(archive).json()["code"] == "telegram_identity_required"
            csrf = {"X-CSRF-Token": result.json()["csrf_token"]}
            web_owner = result.json()["me"]["user"]["id"]
            body = {"token": token, "password": PASSWORD}
            assert browser.post(f"{api}/prove-email", json=body).status_code == 403
            assert browser.post(f"{api}/prove-email", headers=csrf | bot_headers, json=body).status_code == 401
            assert browser.post(f"{api}/prove-email", headers=csrf, json=body).status_code == 204
            assert browser.post(f"{api}/confirm", headers=csrf, json={"token": token, "confirm": True}).status_code == 403
            preview = browser.post(f"{api}/preview", headers=csrf, json={"token": token})
            assert preview.status_code == 200
            assert preview.json()["telegram_display_name"] == "Owned Telegram"
            assert "telegram_id" not in preview.text
            assert browser.post(f"{api}/confirm", headers=csrf, json={"token": token, "confirm": True}).status_code == 204
            assert browser.get(f"{api}/status").json()["linked"] is True
            assert browser.get(brands, headers=bot_headers).status_code == 403
            monkeypatch.setattr(settings, "WEB_TELEGRAM_BRAND_SELECTION_ENABLED", True)
            assert browser.get(brands).status_code == 401
            brand_list = browser.get(brands, headers=bot_headers)
            assert brand_list.json()["account_name"] == "Web owner"
            assert brand_list.json()["selected_project_id"] is None
            assert brand_list.json()["items"][0]["ready"] is False
            assert browser.get(f"{brands}/{foreign_project}", headers=bot_headers).status_code == 404
            choice, version = asyncio.run(fill_brand(web_owner))
            assert browser.get(f"{brands}/{choice}", headers=bot_headers).json()["ready"] is True
            confirm = {"project_id": choice, "brand_version": version, "confirm": True}
            assert browser.put(selection, headers=bot_headers, json={**confirm, "brand_version": version + 1}).status_code == 404
            assert browser.put(selection, headers=bot_headers, json={**confirm, "confirm": False}).status_code == 422
            assert browser.put(selection, headers=bot_headers, json=confirm).status_code == 200
            assert browser.get(brands, headers=bot_headers).json()["selected_project_id"] == choice
            monkeypatch.setattr(settings, "WEB_TELEGRAM_BRAND_GENERATION_ENABLED", True)
            monkeypatch.setattr(settings, "OPENAI_BASE_URL", "https://api.openai.com/v1")

            async def fixture_generation(_, db, state):
                await TaskFinalizationService.check_owned(db, state)
                assert state.web_brand_reference["project_id"] == choice
                assert state.generation_answers["audience"] == "Audience"
                assert state.generation_answers["goals"] == ["Goal"]
                await TaskFinalizationService.finish_clarification(db, state)
                return {"status": "need_info", "session_id": state.session_id, "questions": [{"key": "period", "question": "Период?"}]}

            monkeypatch.setattr(TaskPipelineService, "_continue_session", fixture_generation)
            generation = browser.post("/tasks/start", headers=bot_headers, json={
                "user": {"telegram_id": actor}, "agent_type": "strategy", "task_description": "Prepare a strategy",
                "answers": {"audience": "Other audience", "goals": ["Other goal"]}, "mode": "text",
            })
            assert generation.status_code == 200
            session_id = generation.json()["session_id"]
            chat = AsyncMock(return_value={
                "reply": "Saved fake response", "follow_up_question": None, "actions": [], "debug": {},
            })
            monkeypatch.setattr(ChatService, "handle", chat)
            reply = browser.post("/chat/message", headers=bot_headers, json={
                "user_id": f"tg:{actor}", "text": "Discuss the selected brand",
                "request_key": f"tg:{actor}:{actor}:8001",
            })
            assert reply.status_code == 200
            assert chat.await_args.kwargs["selected_brand"]["audience"] == "Audience"
            assert chat.await_args.kwargs["memory_user_id"].startswith(f"tg:{actor}:web:")
            image = AsyncMock(return_value={"image_ids": ["a" * 32], "mode": "simple", "preset_id": "telegram_post"})
            monkeypatch.setattr(images_router.image_orchestrator, "generate", image)
            assert browser.post("/images/generate", headers=bot_headers, json={
                "platform": "telegram", "use_case": "post", "message": "Make a visual", "request_key": "visual",
                "brand": {"audience": "Native Telegram audience"},
            }).status_code == 200
            assert image.await_args.kwargs["brand"]["audience"] == "Audience"
            queued = browser.post("/workflows", headers=bot_headers, json={
                "request_key": "selected-brand-workflow", "competitor_url": "https://example.com",
                "product": "Native product", "audience": "Native audience", "goal": "Native goal",
            })
            assert queued.status_code == 202
            workflow_id = queued.json()["run_id"]

            async def workflow_snapshot():
                async with mvp_database() as db:
                    run = await db.get(MarketingRun, workflow_id)
                    return run.input_json, run.state_json["web_brand_reference"]

            snapshot, reference = asyncio.run(workflow_snapshot())
            assert snapshot["audience"] == "Audience"
            assert reference["project_id"] == choice
            assert reference["brand_version"] == version

            post_model = FakeModel()
            post_api = configured(mvp_database, IntentKind.POST_GENERATION, module_model=post_model)
            monkeypatch.setattr(app.state, "copilot_api", post_api, raising=False)
            post_key = f"tg:{actor}:{actor}:8003"
            generated = browser.post("/copilot/execute", headers=bot_headers, json={
                "request_key": post_key, "message": "Write a marketing post",
                "context": {"message": "Introduce appointment reminders"},
            })
            assert generated.status_code == 200 and generated.json()["kind"] == "MODULE_RESULT", generated.json()
            provider_input = post_model.calls[0]["text"]
            assert all(value in provider_input for value in ("Product", "Audience", "Goal"))
            assert "Native Telegram brand" not in provider_input

            graph_model = AsyncMock()
            copilot = configured(mvp_database, IntentKind.MARKETING_STRATEGY, module_model=graph_model)
            app.state.copilot_api = copilot
            execute = {
                "request_key": f"tg:{actor}:{actor}:8002", "message": "Build a strategy",
                "context": {
                    "customer_job_or_need": "Schedule appointments",
                    "relevant_alternative": "Manual scheduling",
                    "product_truth": "Appointment reminders",
                    "message": "Try reminders",
                },
            }
            started = browser.post("/copilot/execute", headers=bot_headers, json=execute)
            assert started.status_code == 202, started.json()
            selected_graph_id = started.json()["run_id"]

            async def graph_snapshot():
                async with mvp_database() as db:
                    run = await db.get(MarketingRun, selected_graph_id)
                    job = await db.scalar(select(Job.job_id).where(Job.marketing_run_id == selected_graph_id).limit(1))
                    return run.input_json["telegram_brand"], job

            graph_provenance, graph_job = asyncio.run(graph_snapshot())
            assert graph_provenance == {"actor": actor, "reference": reference}
            assert graph_job is not None
            assert browser.delete(selection, headers=bot_headers).status_code == 204
            worker = ModuleGraphWorker(copilot.copilot.graph_service)
            assert asyncio.run(worker.once(graph_job))
            graph_model.assert_not_awaited()
            assert browser.get(f"/copilot/executions/{execute['request_key']}", headers=bot_headers).json() == started.json()
            assert browser.get(f"/copilot/executions/{post_key}", headers=bot_headers).json() == generated.json()
            assert len(post_model.calls) == 1
            assert browser.get(brands, headers=bot_headers).json()["selected_project_id"] is None
            assert browser.post("/tasks/answer", headers=bot_headers, json={
                "session_id": session_id, "key": "period", "value": "30 days",
            }).json()["detail"] == "web_brand_changed"
            assert browser.put(selection, headers=bot_headers, json=confirm).status_code == 200
            listing = browser.get(archive)
            assert listing.status_code == 200
            assert listing.headers["Cache-Control"] == "private, no-store"
            assert {item["public_id"] for item in listing.json()["items"]} == {
                "l:chat", f"t:{task_id}", f"g:{graph_id}", f"w:{workflow_id}", f"g:{selected_graph_id}",
                f"r:{ExecutionStore.identity(owner_id, post_key)}",
            }
            with recovery_mode(monkeypatch, tmp_path, mvp_database):
                assert browser.get(archive).json() == listing.json()
                assert browser.get(f"{archive}/t:{task_id}").json()["sections"][0]["text"] == "Saved result"
                assert browser.get(f"{archive}/t:{foreign_task_id}").status_code == 404
                assert browser.get(f"{archive}/g:{graph_id}/discussion").status_code == 200
                assert browser.get(f"{archive}/l:chat/conversation").status_code == 200
            assert "source_id" not in listing.text and "capabilities" not in listing.text
            assert browser.get(f"{archive}?source_type=conversation").json()["items"] == []
            assert browser.get(f"{archive}?limit=51").status_code == 422
            assert browser.get(f"{archive}/c:1/conversation").status_code == 404
            assert browser.get(f"{archive}/invalid/conversation").status_code == 404
            assert browser.get(f"{archive}/t:{foreign_task_id}").status_code == 404
            assert browser.get(f"{archive}/t:{task_id}").json()["sections"] == [
                {"heading": "Результат задачи", "text": "Saved result"},
            ]
            assert browser.get(f"{archive}/t:{task_id}/discussion").json() == {
                "schema_version": "web_api.v2", "next_offset": None,
                "turns": [{"question": "Original question", "reply": "Original reply"}],
            }
            assert browser.get(f"{archive}/t:{foreign_task_id}/discussion").status_code == 404
            assert browser.get(f"{archive}/g:{graph_id}/discussion").json() == {
                "schema_version": "web_api.v2", "next_offset": None,
                "turns": [{"question": "Mentor question", "reply": "Saved mentor reply"}],
            }
            assert browser.get(brand).json()["brand_name"] == "Native Telegram brand"
            assert "extra_json" not in browser.get(brand).text
            assert browser.get(f"{archive}/l:chat/conversation").json() == {
                "schema_version": "web_api.v2", "older_messages_omitted": False,
                "messages": [{"role": "user", "text": "Owned archive message"}],
            }
            assert browser.post(f"{api}/unlink", headers=csrf, json={"password": PASSWORD}).status_code == 204
            assert browser.get("/v2/me").status_code == 401
            assert browser.get(archive).status_code == 401
            assert browser.get(brand).status_code == 401
            assert browser.get(f"{archive}/t:{task_id}/discussion").status_code == 401
            assert browser.get(brands, headers=bot_headers).status_code == 404
            assert browser.put(selection, headers=bot_headers, json=confirm).status_code == 404
            assert browser.post(f"{URL}/login", json={"email": email, "password": PASSWORD}).status_code == 200
            assert browser.get(f"{archive}/l:chat/conversation").json()["code"] == "telegram_identity_required"
    finally:
        async def cleanup():
            async with mvp_database.begin() as db:
                records = select(AccountLink.id).where(AccountLink.telegram_user_id == owner_id)
                await db.execute(delete(LinkedTelegramBrandSelection).where(LinkedTelegramBrandSelection.link_id.in_(records)))
                await db.execute(delete(ActiveAccountLink).where(ActiveAccountLink.link_id.in_(records)))
                await db.execute(delete(AccountLink).where(AccountLink.telegram_user_id == owner_id))
                await db.execute(delete(Message).where(Message.user_id.in_((own_key, foreign_key))))
                await db.execute(delete(Conversation).where(Conversation.user_id.in_((own_key, foreign_key))))
                await db.execute(delete(Task).where(Task.id.in_((task_id, foreign_task_id))))
                await db.execute(delete(TaskSessionRecord).where(TaskSessionRecord.user_id == str(actor)))
                await db.execute(delete(MarketingRun).where(MarketingRun.user_id == owner_id))
                await db.execute(delete(BrandProfile).where(BrandProfile.user_id == owner_id))
                await db.execute(delete(User).where(User.id == owner_id))

        asyncio.run(cleanup())


def test_telegram_owner_adds_and_removes_email_without_creating_another_user(email_api, mvp_database, monkeypatch):
    email, sent = email_api
    actor = uuid.uuid4().int >> 80
    path = f"{URL}/attachment"

    async def seed():
        async with mvp_database.begin() as db:
            owner = User(telegram_id=actor, first_name="Original owner")
            db.add(owner)
            await db.flush()
            await project_onboarding.initialize(db, owner.id)
            grant = await web_auth.rotate_session(db, owner.id, None, "telegram")
            alternate = await web_auth.rotate_session(db, owner.id, None, "telegram")
            return owner.id, grant.secret, alternate.secret

    owner_id, cookie, alternate_cookie = asyncio.run(seed())
    try:
        with (
            closing(TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})) as browser,
            closing(TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})) as alternate,
        ):
            browser.cookies.set(SESSION, cookie, domain="cabinet.test")
            alternate.cookies.set(SESSION, alternate_cookie, domain="cabinet.test")
            csrf_path = "/v2/auth/csrf"
            csrf = {"X-CSRF-Token": browser.get(csrf_path).json()["csrf_token"]}
            alternate_csrf = {"X-CSRF-Token": alternate.get(csrf_path).json()["csrf_token"]}
            assert browser.post(f"{path}/start", headers=csrf, json={"email": email}).json()["code"] == "feature_disabled"
            for flag in ("WEB_ACCOUNT_LINKING_ENABLED", "WEB_TELEGRAM_LOGIN_ENABLED", "WEB_EMAIL_ATTACHMENT_ENABLED"):
                monkeypatch.setattr(settings, flag, True)
            assert browser.post(f"{path}/start", json={"email": email}).json()["code"] == "csrf_failed"
            assert browser.post(f"{path}/start", headers=csrf, json={"email": email}).status_code == 202
            assert sent[-1].kind == "attach"
            token = sent[-1].token
            body = {"token": token, "password": PASSWORD, "confirm": True}
            assert alternate.post(f"{path}/confirm", headers=alternate_csrf, json=body).status_code == 403
            response = browser.post(f"{path}/confirm", headers=csrf, json=body)
            assert response.status_code == 200
            assert response.json()["me"]["user"]["id"] == owner_id
            assert {item["provider"] for item in response.json()["me"]["identities"]} == {"telegram", "email"}
            assert alternate.post(f"{path}/confirm", headers=alternate_csrf, json=body).status_code == 403
            assert browser.post(f"{URL}/login", json={"email": email, "password": PASSWORD}).json()["me"]["user"]["id"] == owner_id
            assert browser.get("/v2/me/telegram-history").status_code == 200
            assert alternate.post(f"{path}/unlink", headers=alternate_csrf, json={"password": "invalid"}).status_code == 403
            assert alternate.post(f"{path}/unlink", headers=alternate_csrf, json={"password": PASSWORD}).status_code == 204
            assert browser.get("/v2/me").status_code == 401
            assert browser.post(f"{URL}/login", json={"email": email, "password": PASSWORD}).status_code == 401
            remaining = alternate.get("/v2/me").json()
            assert remaining["user"]["id"] == owner_id
            assert [item["provider"] for item in remaining["identities"]] == ["telegram"]
    finally:
        async def cleanup():
            async with mvp_database.begin() as db:
                await db.execute(delete(User).where(User.id == owner_id))

        asyncio.run(cleanup())



def test_telegram_archive_png_requires_link_owner_and_accepted_workflow(
    email_api, mvp_database, monkeypatch, tmp_path,
):
    from datetime import datetime, timedelta, timezone

    from PIL import Image

    from app.workflows.executors import MarketingExecutors
    from app.workflows.service import WorkItem
    from tests.workflow_fakes import FakeAnalyzer, FakeImages, FakeModel as WorkflowModel

    monkeypatch.setattr(settings, "WEB_ACCOUNT_LINKING_ENABLED", True)
    monkeypatch.setattr(settings, "WEB_FIRST_TELEGRAM_ATTACHMENT_ENABLED", True)
    monkeypatch.setattr(settings, "IMAGE_STORAGE_PATH", str(tmp_path))
    actor = int(uuid.uuid4().hex[:12], 16)
    run_id, unrelated_id = uuid.uuid4().hex, uuid.uuid4().hex
    timestamp = datetime.now(timezone.utc) - timedelta(days=30)
    snapshot = {"captured_at": timestamp.isoformat(), "product": "Course", "audience": "Students",
                "goal": "Applications", "competitor_url": "https://example.com", "brand": {}, "telegram_id": actor}
    model, images = WorkflowModel(), FakeImages()

    async def seed():
        executors = MarketingExecutors(model_call=model, analyzer=FakeAnalyzer(), images=images)
        analysis = await executors.execute(WorkItem("fixture-analysis", run_id, "analysis", "lease", snapshot, {}))
        creative = await executors.execute(
            WorkItem("fixture-creative", run_id, "creative", "lease", snapshot, {"analysis": analysis})
        )
        image_id = creative["images"][0]["image_id"]
        creative["images"][0]["url"] = "https://discard.test/not-returned"
        async with mvp_database.begin() as db:
            owner, foreign = User(telegram_id=actor), User(telegram_id=actor + 1)
            db.add_all((owner, foreign))
            await db.flush()
            db.add_all(FirstTelegramAttachment(user_id=user.id, telegram_id=user.telegram_id, activated_at=timestamp)
                       for user in (owner, foreign))
            db.add_all(MarketingRun(run_id=rid, user_id=owner.id, workflow_type="marketing_mvp.v1", status="completed",
                                    input_json=snapshot, state_json={}, created_at=timestamp.replace(tzinfo=None))
                       for rid in (run_id, unrelated_id))
            await db.flush()
            for step, artifact in (("analysis", analysis), ("creative", creative)):
                db.add(MarketingArtifact(run_id=run_id, artifact_key=step, artifact_type=artifact["schema_version"],
                                         step=step, payload_json=artifact))
            db.add(MarketingArtifact(run_id=unrelated_id, artifact_key="analysis", artifact_type=analysis["schema_version"],
                                     step="analysis", payload_json={**analysis, "run_id": unrelated_id}))
            owner_cookie = (await web_auth.rotate_session(db, owner.id, None, "email")).secret
            foreign_cookie = (await web_auth.rotate_session(db, foreign.id, None, "email")).secret
            return owner.id, foreign.id, owner_cookie, foreign_cookie, image_id

    owner_id, foreign_id, owner_cookie, foreign_cookie, image_id = asyncio.run(seed())
    path = tmp_path / str(actor) / f"{image_id}.png"
    Image.new("RGB", (1, 1)).save(path)
    png = path.read_bytes()
    source_path = f"/v2/me/telegram-history/w:{run_id}"
    image_path = f"{source_path}/images/{image_id}"

    async def revoke():
        async with mvp_database.begin() as db:
            grant = await db.get(FirstTelegramAttachment, owner_id)
            grant.revoked_at = datetime.now(timezone.utc)

    async def cleanup():
        async with mvp_database.begin() as db:
            await db.execute(delete(MarketingRun).where(MarketingRun.run_id.in_((run_id, unrelated_id))))
            await db.execute(delete(User).where(User.id.in_((owner_id, foreign_id))))

    try:
        with closing(TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})) as browser:
            assert browser.get(image_path).status_code == 401
            browser.cookies.set(SESSION, foreign_cookie)
            assert browser.get(image_path).status_code == 404
            browser.cookies.set(SESSION, owner_cookie)
            detail = browser.get(source_path)
            assert detail.status_code == 200 and detail.json()["image_ids"] == [image_id]
            with recovery_mode(monkeypatch, tmp_path, mvp_database):
                assert browser.get(source_path).json() == detail.json()
                assert browser.get(image_path).content == png
                browser.cookies.set(SESSION, foreign_cookie)
                assert browser.get(image_path).status_code == 404
                browser.cookies.set(SESSION, owner_cookie)
            assert "discard.test" not in detail.text
            for _ in range(2):
                downloaded = browser.get(image_path)
                assert downloaded.status_code == 200 and downloaded.content == png
                assert downloaded.headers["Content-Type"] == "image/png"
                assert downloaded.headers["Cache-Control"] == "private, no-store"
            assert browser.get(f"/v2/me/telegram-history/w:{unrelated_id}/images/{image_id}").status_code == 404
            path.unlink()
            assert browser.get(image_path).status_code == 404
            assert browser.get(source_path).json()["image_ids"] == [image_id]
            path.write_bytes(png)
            asyncio.run(revoke())
            with recovery_mode(monkeypatch, tmp_path, mvp_database):
                assert browser.get(image_path).json()["code"] == "telegram_identity_required"
            assert browser.get(image_path).status_code == 409
            assert browser.get(image_path).json()["code"] == "telegram_identity_required"
    finally:
        asyncio.run(cleanup())
    assert len(model.calls) == 2 and len(images.calls) == 1

def test_email_owner_adds_new_telegram_actor_and_can_revoke_its_web_access(email_api, mvp_database, monkeypatch):
    email, sent = email_api
    actor = uuid.uuid4().int >> 80
    bot_token = "offline Telegram attachment fixture"
    monkeypatch.setattr(settings, "BOT_BACKEND_TOKEN", bot_token)
    monkeypatch.setattr(settings, "WEB_ACCOUNT_LINKING_ENABLED", True)
    api = "/v2/account-links"
    proof_path = "/internal/identity/account-link-prove"
    brands = "/internal/identity/linked-web-brands"
    archive = "/v2/me/telegram-history"
    bot_headers = {"Authorization": f"Bearer {bot_token}", "X-Telegram-User-ID": str(actor)}

    async def telegram_session(owner_id):
        async with mvp_database.begin() as db:
            assert (await db.get(User, owner_id)).telegram_id == actor
            saved = await db.get(FirstTelegramAttachment, owner_id)
            assert saved.telegram_id == actor and saved.revoked_at is None
            await web_auth.issue(db, actor)
            return (await web_auth.rotate_session(db, owner_id, None, "telegram")).secret

    async def ready_brand(owner_id):
        async with mvp_database.begin() as db:
            project_id = await db.scalar(select(Project.id).where(Project.default_for_user == owner_id))
            profile = await db.get(ProjectBrand, project_id)
            profile.product_description = "Product"
            profile.audience = "Audience"
            profile.goals = ["Goal"]
            return str(project_id), profile.version

    async def verify_revocation(owner_id, telegram_cookie):
        async with mvp_database.begin() as db:
            assert (await db.get(User, owner_id)).telegram_id == actor
            assert (await db.get(FirstTelegramAttachment, owner_id)).revoked_at is not None
            assert await web_auth.authenticate(db, telegram_cookie) is None
            with pytest.raises(web_auth.InvalidLogin):
                await web_auth.issue(db, actor)
            with pytest.raises(IntegrityError):
                async with db.begin_nested():
                    await db.execute(update(User).where(User.id == owner_id).values(telegram_id=actor + 1))

    with closing(TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})) as browser:
        result = browser.post(f"{URL}/register", json={"name": "First owner", "email": email, "password": PASSWORD})
        assert result.status_code == 202
        result = browser.post(f"{URL}/verify", json={"token": sent[-1].token, "password": PASSWORD})
        owner_id = result.json()["me"]["user"]["id"]
        csrf = {"X-CSRF-Token": result.json()["csrf_token"]}
        token = browser.post(f"{api}/start", headers=csrf, json={"password": PASSWORD}).json()["token"]
        assert browser.post(proof_path, headers=bot_headers, json={"token": token}).status_code == 401
        monkeypatch.setattr(settings, "WEB_FIRST_TELEGRAM_ATTACHMENT_ENABLED", True)
        assert browser.post(proof_path, headers=bot_headers, json={"token": token}).status_code == 204
        different = {**bot_headers, "X-Telegram-User-ID": str(actor + 1)}
        assert browser.post(proof_path, headers=different, json={"token": token}).status_code == 401
        assert browser.post(f"{api}/confirm", headers=csrf, json={"token": token, "confirm": True}).status_code == 403
        preview = browser.post(f"{api}/preview", headers=csrf, json={"token": token})
        assert preview.status_code == 200 and preview.json()["telegram_history"] == 0
        assert browser.post(f"{api}/confirm", headers=csrf, json={"token": token, "confirm": True}).status_code == 204
        assert browser.post(f"{api}/confirm", headers=csrf, json={"token": token, "confirm": True}).status_code == 403
        assert browser.get(f"{api}/status").json()["kind"] == "telegram_attachment"
        assert browser.get(archive).status_code == 200
        assert browser.get("/v2/me").json()["user"]["id"] == owner_id
        monkeypatch.setattr(settings, "WEB_TELEGRAM_BRAND_SELECTION_ENABLED", True)
        project_id, version = asyncio.run(ready_brand(owner_id))
        listing = browser.get(brands, headers=bot_headers).json()
        assert listing["account_name"] == "First owner"
        assert [project["project_id"] for project in listing["items"]] == [project_id]
        assert browser.put("/internal/identity/linked-web-brand-selection", headers=bot_headers, json={
            "project_id": project_id, "brand_version": version, "confirm": True,
        }).status_code == 200
        assert browser.get(brands, headers=bot_headers).json()["selected_project_id"] == project_id
        telegram_cookie = asyncio.run(telegram_session(owner_id))
        assert browser.post(f"{api}/unlink", headers=csrf, json={"password": PASSWORD}).status_code == 204
        assert browser.get(brands, headers=bot_headers).status_code == 404
        asyncio.run(verify_revocation(owner_id, telegram_cookie))
        result = browser.post(f"{URL}/login", json={"email": email, "password": PASSWORD})
        assert result.json()["me"]["user"]["id"] == owner_id
        assert browser.get(archive).json()["code"] == "telegram_identity_required"
        csrf = {"X-CSRF-Token": result.json()["csrf_token"]}
        token = browser.post(f"{api}/start", headers=csrf, json={"password": PASSWORD}).json()["token"]
        assert browser.post(proof_path, headers=bot_headers, json={"token": token}).status_code == 204
        assert browser.post(f"{api}/preview", headers=csrf, json={"token": token}).status_code == 200
        assert browser.post(f"{api}/confirm", headers=csrf, json={"token": token, "confirm": True}).status_code == 204
        assert browser.get(archive).status_code == 200
        assert browser.get(brands, headers=bot_headers).json()["selected_project_id"] is None
