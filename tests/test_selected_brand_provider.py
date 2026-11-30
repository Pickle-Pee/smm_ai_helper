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
