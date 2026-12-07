import asyncio
from unittest.mock import AsyncMock

import pytest

from app.llm.provider_admission import check_provider_admission, has_provider_admission
from app.services import telegram_brand_selection as selection
from app.services.image_orchestrator import ImageOrchestrator


def test_revocation_after_image_brief_prevents_image_request(monkeypatch):
    reference = {"project_id": "fixture", "brand_version": 3, "proof_key": "link:fixture"}
    backend = AsyncMock(side_effect=[None, selection.SelectionUnavailable()])
    monkeypatch.setattr(selection, "_recheck_generation_reference", backend)
    image = AsyncMock()
    monkeypatch.setattr("app.services.image_orchestrator.generate_image", image)
    pipeline = ImageOrchestrator()
    pipeline.brief_agent.run = AsyncMock(return_value={"mode": "simple", "background_prompt": "fixture"})

    async def exercise():
        with selection.selected_brand_provider(123, reference):
            with pytest.raises(selection.SelectionUnavailable):
                await pipeline.generate("telegram", "post", "Fixture", {"audience": "Web"}, None, user_id="123")
        pipeline.brief_agent.run.assert_awaited_once()
        image.assert_not_called()
        assert backend.await_count == 2
        assert not has_provider_admission()
        await check_provider_admission()
        assert backend.await_count == 2

    asyncio.run(exercise())


def test_revocation_after_text_reservation_prevents_provider_post():
    from app.llm.openai_text import _post_response
    from app.llm.provider_admission import provider_admission
    from app.llm.telemetry import responses_receipts

    admission = AsyncMock(side_effect=[None, selection.SelectionUnavailable()])
    reserve, finish = AsyncMock(), AsyncMock()
    client = AsyncMock()

    async def exercise():
        with provider_admission(admission), responses_receipts((reserve, finish)):
            with pytest.raises(selection.SelectionUnavailable):
                await _post_response(client, "https://provider.test", headers={},
                                     payload={"model": "fixture", "max_output_tokens": 400}, single_attempt=True)

    asyncio.run(exercise())
    reserve.assert_awaited_once()
    client.post.assert_not_awaited()
    finish.assert_awaited_once()
    assert finish.await_args.args[0]["request_not_sent"] is True
