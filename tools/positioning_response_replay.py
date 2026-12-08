"""Replay private POSITIONING response text through the production validators.

Run offline with a diagnostic snapshot and a JSON bundle with model, generation
and optional verification. Each response object contains text (the extracted
provider output, verbatim) and schema_sha256 (from provider telemetry). Match
the original runtime feature flags and source revision before running.
"""

import argparse
import asyncio
import json
import logging
import os
from pathlib import Path
from types import SimpleNamespace

from tools.positioning_diagnostics import DiagnosticError, SNAPSHOT_LIMIT, capture_wire, measurement, restore_snapshot


def load_json(path):
    with path.open("rb") as stream:
        raw = stream.read(SNAPSHOT_LIMIT + 1)
    if len(raw) > SNAPSHOT_LIMIT:
        raise DiagnosticError("input_too_large")
    return json.loads(raw)


async def replay(request, bundle):
    from jsonschema import Draft202012Validator
    from app.config import settings
    from app.module_execution.acceptance import fully_accepted
    from app.module_execution.executors.common import (
        ExecutorOutputError, ResultContractError, StatementSemanticsError, _invalid_constant, _unique_object,
    )
    from app.module_registry import ModuleResultStatus
    from app.orchestration_runtime.claim_verification import review_positioning, verification_inputs
    from app.orchestration_runtime.composition import build_production_graph_runtime
    from app.orchestration_runtime.service import evaluate_result
    from app.workflows.queue import GRAPH_WAKEUP_KEY

    report = {"generation": {}, "verification": {"state": "not_run"}, "quality_gate": "not_run"}

    async def response(phase, **call):
        record = report[phase]
        captured = bundle[phase]
        wire = await capture_wire(call, model=bundle["model"])
        schema = wire["text"]["format"]["schema"]
        matched = measurement(schema)["sha256"] == captured["schema_sha256"]
        record["schema_matches_capture"] = matched
        if not matched:
            raise DiagnosticError("schema_fingerprint_mismatch")
        raw = captured["text"]
        if not isinstance(raw, str) or len(raw) > 131072:
            raise DiagnosticError("response_text_invalid")
        try:
            parsed = json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
        except (ValueError, RecursionError):
            record.update(json_valid=False, provider_schema_valid=None)
        else:
            record.update(json_valid=True, provider_schema_valid=Draft202012Validator(schema).is_valid(parsed))
        return raw

    async def generation(**call):
        return await response("generation", **call)

    async def verification(**call):
        return await response("verification", **call)

    async def no_external_io(*args, **kwargs):
        raise DiagnosticError("unexpected_external_io")

    runtime = build_production_graph_runtime(queue=SimpleNamespace(key=GRAPH_WAKEUP_KEY),
        sessions=no_external_io, model_call=generation, analyzer=SimpleNamespace(analyze=no_external_io))
    executor = runtime.executors.resolve("positioning.v1")
    try:
        result = await executor.execute(request)
    except ExecutorOutputError as exc:
        report["generation"]["executor_stage"] = exc.stage.value
        if isinstance(exc, StatementSemanticsError):
            report["generation"]["rule"] = exc.rule.value
        if isinstance(exc, ResultContractError):
            report["generation"]["rule"] = exc.failure_rule.value
        return report
    if result.normalized_result.module_status is ModuleResultStatus.BLOCKED:
        report["generation"]["executor_stage"] = "blocked"
        return report
    report["generation"]["executor_stage"] = "accepted"

    if settings.POSITIONING_DURABLE_VERIFICATION_ENABLED:
        if "verification" not in bundle:
            report["verification"]["state"] = "capture_required"
            return report
        verdict = await review_positioning(verification, result, verification_inputs(request))
        report["verification"]["state"] = verdict["status"]
        report["verification"]["missing_outputs"] = sorted(
            name for name, fulfilled in verdict.get("output_fulfillment", {}).items() if not fulfilled)
        if verdict["status"] != "verified":
            return report

    quality = evaluate_result(request.execution_id, result, request.upstream_results)
    report["quality_gate"] = "accepted" if fully_accepted(
        result, quality["accepted_result_ids"], quality["accepted_claim_ids"]) else "rejected"
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--job-id", required=True)
    args = parser.parse_args(argv)
    os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://offline:offline@localhost/offline")
    os.environ.setdefault("TELEGRAM_BOT_TOKEN", "offline")
    os.environ.setdefault("OPENAI_API_KEY", "offline")

    async def run():
        request = await restore_snapshot(load_json(args.snapshot), run_id=args.run_id, job_id=args.job_id)
        return await replay(request, load_json(args.bundle))

    previous = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        report = asyncio.run(run())
    except DiagnosticError as exc:
        print(json.dumps({"error": str(exc)}))
        return 2
    except Exception:
        print(json.dumps({"error": "diagnostic_failed"}))
        return 2
    finally:
        logging.disable(previous)
    print(json.dumps(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
