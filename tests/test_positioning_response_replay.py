import asyncio

import httpx
import pytest

from app.config import settings
from app.module_execution.executors import PositioningExecutor
from app.module_registry import ModuleId
from app.orchestration_runtime.contracts import module_job_id
from tests.test_module_executors import FakeModel, request
from tools.positioning_diagnostics import DiagnosticError, capture_wire, measurement
from tools.positioning_response_replay import replay


def test_offline_replay_separates_json_schema_executor_and_quality_gate(monkeypatch):
    def offline(*args, **kwargs):
        pytest.fail("replay attempted a live HTTP call")

    monkeypatch.setattr(httpx, "AsyncClient", offline)
    for flag in ("POSITIONING_SCHEMA_PROJECTION_ENABLED", "POSITIONING_MINIMAL_PROVIDER_SCHEMA_ENABLED",
                 "POSITIONING_PRODUCT_SUPPORT_WIRE_ENABLED", "POSITIONING_SUPPORT_SELECTION_WIRE_ENABLED",
                 "POSITIONING_DURABLE_VERIFICATION_ENABLED"):
        monkeypatch.setattr(settings, flag, False)

    async def verify():
        invocation = request(ModuleId.POSITIONING, identity=module_job_id("a" * 64, 1, "positioning"))
        captured = {}
        model = FakeModel()

        async def record(**call):
            text = await model(**call)
            wire = await capture_wire(call, model="gpt-6-luna")
            captured.update(text=text, schema_sha256=measurement(wire["text"]["format"]["schema"])["sha256"])
            return text

        await PositioningExecutor(model_call=record).execute(invocation)
        bundle = {"model": "gpt-6-luna", "generation": captured}
        accepted = await replay(invocation, bundle)
        assert accepted["generation"] == {"schema_matches_capture": True, "json_valid": True,
            "provider_schema_valid": True, "executor_stage": "accepted"}
        assert accepted["quality_gate"] == "accepted"

        captured["text"] = "{invalid"
        malformed = await replay(invocation, bundle)
        assert malformed["generation"]["json_valid"] is False
        assert malformed["generation"]["provider_schema_valid"] is None
        assert malformed["generation"]["executor_stage"] == "json_invalid"
        assert malformed["quality_gate"] == "not_run"

        captured["text"] = "{}"
        schema_invalid = await replay(invocation, bundle)
        assert schema_invalid["generation"]["json_valid"] is True
        assert schema_invalid["generation"]["provider_schema_valid"] is False
        assert schema_invalid["generation"]["executor_stage"] == "schema_invalid"

        captured["schema_sha256"] = "0" * 64
        with pytest.raises(DiagnosticError, match="schema_fingerprint_mismatch"):
            await replay(invocation, bundle)

    asyncio.run(verify())
