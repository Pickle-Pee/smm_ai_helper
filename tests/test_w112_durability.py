"""Transport ordering on synthetic success. No provider or DB needed."""
import asyncio

import httpx
import pytest

from app.llm import openai_text
from app.llm.telemetry import responses_receipts
from tests.test_graph_model_adapter import install_transport


@pytest.mark.parametrize("fault", [False, True])
def test_checkpoint_attempt_precedes_finished_logging(monkeypatch, fault):
    observed = []

    def log(fields, **kwargs):
        assert "PRIVATE" not in str(fields)
        observed.append(fields["event"])

    async def before(fields):
        observed.append("reserved")

    async def replay(payload):
        return None

    async def checkpoint(fields, text, payload):
        assert text == "PRIVATE"
        observed.append("checkpoint")
        if fault:
            raise RuntimeError("offline")

    install_transport(monkeypatch, lambda _: httpx.Response(200, json={
        "status": "completed", "output_text": "PRIVATE",
    }))
    monkeypatch.setattr(openai_text, "_log_provider_event", log)
    with responses_receipts((before, checkpoint, replay)):
        call = openai_text.chat([{"role": "user", "content": "synthetic"}], "offline")
        if fault:
            with pytest.raises(RuntimeError, match="offline"):
                asyncio.run(call)
        else:
            assert asyncio.run(call) == ("PRIVATE", {})
    assert observed == ["reserved", "started", "checkpoint", "finished"]
