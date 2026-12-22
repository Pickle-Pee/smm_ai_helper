"""Direct bot API. Isolated PostgreSQL, fake brief and PNG, no external HTTP."""
import asyncio
import os
import signal
import subprocess
import sys
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import delete, select

from app.config import settings
from app.db import get_session
from app.main import app
from app.models import MarketingRun, User
from app.routers import images
from app.schemas import ImageGenerateRequest
from app.services import direct_images
from app.services.image_orchestrator import ImageOrchestrator
from app.workflows.schemas import StartImageRequest
from app.workflows.service import MarketingWorkflowService, WorkflowError
from bot.backend import actor_headers
from tests.postgresql_support import mvp_database
from tests.test_image_generation import png
from tests.test_web_auth_postgresql import actors
from tests.test_web_session_http import client


BODY = {"request_key": "direct-test", "message": "Synthetic tea"}
URL = "/images/generate"


def fake():
    service = ImageOrchestrator()
    service.brief_agent.run = AsyncMock(return_value={"mode": "simple"})
    service._get_background = AsyncMock(return_value=png("red"))
    return service


@pytest.fixture
def direct(mvp_database, actors, monkeypatch, tmp_path):
    async def database():
        async with mvp_database() as db:
            yield db

    async def cleanup():
        async with mvp_database.begin() as db:
            await db.execute(delete(MarketingRun).where(
                MarketingRun.user_id.in_(select(User.id).where(User.telegram_id.in_(actors)))))

    monkeypatch.setitem(app.dependency_overrides, get_session, database)
    monkeypatch.setattr(settings, "BOT_BACKEND_TOKEN", "offline-image-test")
    monkeypatch.setattr(settings, "IMAGE_STORAGE_PATH", str(tmp_path))
    service = fake()
    monkeypatch.setattr(images, "image_orchestrator", service)
    try:
        yield service
    finally:
        asyncio.run(cleanup())


def test_concurrent_replay_and_media_loss(direct, actors, mvp_database, monkeypatch, tmp_path):
    async def exercise():
        actor, other = actors
        entered, release = asyncio.Event(), asyncio.Event()

        async def hold(**kwargs):
            entered.set()
            await release.wait()
            return {"mode": "simple"}

        direct.brief_agent.run.side_effect = hold
        async with client() as api:
            def post(**fields):
                return api.post(URL, headers=actor_headers(actor), json={**BODY, **fields})

            assert (await api.post(URL, headers=actor_headers(actor), json={"message": "tea"})).status_code == 422
            assert (await post(message="bad\x00input")).status_code == 422
            first = asyncio.create_task(post(variants=2))
            await asyncio.wait_for(entered.wait(), 10)
            try:
                assert (await post(variants=2)).status_code == 409
                with pytest.raises(WorkflowError):
                    await MarketingWorkflowService(mvp_database).start_image(actor, StartImageRequest(**BODY), {})
            finally:
                release.set()
            accepted = await first
            assert accepted.status_code == 200
            assert (await post(message="coffee")).status_code == 409
            replacement = fake()
            monkeypatch.setattr(images, "image_orchestrator", replacement)
            replay = await post(variants=2)
            assert replay.json() == accepted.json()
            for item in replay.json()["images"]:
                url = item["url"]
                a = await api.get(url, headers=actor_headers(actor))
                b = await api.get(url, headers=actor_headers(actor))
                assert a.status_code == 200 and a.content == b.content
                assert (await api.get(url, headers=actor_headers(other))).status_code == 404
            path = next(tmp_path.rglob("*.png"))
            original = path.read_bytes()
            path.write_bytes(png("blue"))
            assert (await post(variants=2)).status_code == 409
            path.unlink()
            assert (await post(variants=2)).status_code == 409
            path.write_bytes(original)
            assert (await post(variants=2)).json() == accepted.json()
            replacement.brief_agent.run.assert_not_awaited()
            replacement._get_background.assert_not_awaited()
            direct.brief_agent.run.assert_awaited_once()
            assert direct._get_background.await_count == 2

    asyncio.run(exercise())


@pytest.mark.parametrize("damage", ["duplicate", "mode", "preset_id", "token"])
def test_damaged_receipt_cannot_complete_on_replay(direct, actors, mvp_database, tmp_path, damage):
    async def exercise():
        actor = actors[0]
        payload = ImageGenerateRequest(**BODY, variants=2)

        async def submit(service):
            async with mvp_database() as db:
                return await direct_images.generate(db, service, actor, payload, None, None)

        result = await submit(direct)
        async with mvp_database.begin() as db:
            owner = select(User.id).where(User.telegram_id == actor).scalar_subquery()
            row = (await db.scalars(select(MarketingRun).where(MarketingRun.user_id == owner))).one()
            state = dict(row.state_json)
            manifest = dict(state["manifest"])
            if damage == "duplicate":
                # Only one PNG survived. A repeated entry is not a second file.
                (tmp_path / str(actor) / f"{result['image_ids'][1]}.png").unlink()
                for field in ("image_ids", "digests"):
                    manifest[field] = manifest[field][:1] * 2
            elif damage == "token":
                del state["token"]
            else:
                del manifest[damage]
            row.state_json = {**state, "manifest": manifest}
            row.status = "running"

        replacement = fake()
        with pytest.raises(WorkflowError) as error:
            await submit(replacement)
        assert error.value.status == 409
        replacement.brief_agent.run.assert_not_awaited()
        replacement._get_background.assert_not_awaited()

    asyncio.run(exercise())


@pytest.mark.parametrize("cut", ["response", "cancel", "disk", "ack"])
def test_interrupt(direct, actors, mvp_database, monkeypatch, cut):
    async def execute(service):
        async with mvp_database() as db:
            return await direct_images.generate(db, service, actors[0], ImageGenerateRequest(**BODY), None, None)

    async def exercise():
        if cut in ("response", "cancel"):
            direct._get_background.side_effect = TimeoutError if cut == "response" else asyncio.CancelledError
        elif cut == "disk":
            def full(*args, **kwargs):
                raise OSError("disk full")
            monkeypatch.setattr(direct, "_save_image", full)
        else:
            write = direct_images._write

            async def lost(*args, **kwargs):
                await write(*args, **kwargs)
                if kwargs.get("status") == "completed":
                    raise TimeoutError("commit acknowledgement lost")

            monkeypatch.setattr(direct_images, "_write", lost)

        with pytest.raises({"cancel": asyncio.CancelledError, "ack": TimeoutError}.get(cut, WorkflowError)):
            await execute(direct)
        replacement = fake()
        if cut == "ack":
            assert len((await execute(replacement))["image_ids"]) == 1
        else:
            with pytest.raises(WorkflowError):
                await execute(replacement)
        replacement.brief_agent.run.assert_not_awaited()
        direct._get_background.assert_awaited_once()

    asyncio.run(exercise())


async def crash(actor, cut):
    from app.db import AsyncSessionLocal
    service = fake()
    save = service._save_image

    def stop(*args, **kwargs):
        assert service._get_background.await_count == 1
        if cut == "saved":
            save(*args, **kwargs)
        os.kill(os.getpid(), signal.SIGKILL)

    service._save_image = stop
    async with AsyncSessionLocal() as db:
        await direct_images.generate(db, service, int(actor), ImageGenerateRequest(**BODY), None, None)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux API process crash")
@pytest.mark.parametrize("cut", ["received", "saved"])
def test_process_death(direct, actors, tmp_path, cut):
    child = subprocess.run([
        sys.executable, "-c", "from tests.test_direct_images_postgresql import asyncio,crash,sys; "
        "asyncio.run(crash(*sys.argv[1:]))", str(actors[0]), cut,
    ], env={**os.environ, "DATABASE_URL": os.environ["MVP_TEST_DATABASE_URL"],
            "IMAGE_STORAGE_PATH": str(tmp_path)}, timeout=60, check=False)
    assert child.returncode == -signal.SIGKILL

    async def restart():
        async with client() as api:
            headers = actor_headers(actors[0])
            result = await api.post(URL, headers=headers, json=BODY)
            if cut == "saved":
                assert result.status_code == 200
                assert (await api.get(result.json()["images"][0]["url"], headers=headers)).status_code == 200
            else:
                assert result.status_code == 409
            direct.brief_agent.run.assert_not_awaited()

    asyncio.run(restart())
