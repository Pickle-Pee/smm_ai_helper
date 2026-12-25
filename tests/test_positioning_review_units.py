"""Regression for the incomplete, schema-valid review observed in QA-BIZ-13."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from jsonschema import Draft202012Validator

from app.module_execution.errors import ModuleExecutionContractError
from app.orchestration_runtime.claim_verification import review_contract, review_positioning
from tests.test_positioning_review_ranges import atom, source, statement

TEXT = " ".join(f"w{i}" + {17: ",", 23: ",", 26: ".", 31: ".", 43: "."}.get(i, "") for i in range(44))
NAME = "points_of_difference"
ROWS = [statement(TEXT, name=NAME)]
EVIDENCE = {"evd_product": source(TEXT)}


def test_mixed_anchors_with_a_gap_are_no_longer_schema_valid():
    data, schema = review_contract(ROWS, EVIDENCE)
    gap = [atom("clause_18", verdict="UNSUPPORTED"), atom("sentence_27"), atom("sentence_32")]
    report = {"draft_fingerprint": data["draft_fingerprint"], "assessment": "REJECT",
              "reviews": {NAME: {"atoms_complete": True, "output_fulfilled": True, "claims": gap}}}
    assert not Draft202012Validator(schema).is_valid(report)


def test_duplicate_output_cannot_overwrite_an_unreviewed_draft_before_dispatch():
    auditor = AsyncMock(return_value="{}")
    result = SimpleNamespace(payload={"outputs": [statement("Omitted.", name=NAME), *ROWS]})
    with pytest.raises(ModuleExecutionContractError):
        asyncio.run(review_positioning(auditor, result, EVIDENCE))
    auditor.assert_not_awaited()


@pytest.mark.parametrize("case,expected", [
    ("complete", "verified"), ("veto", "rejected"), ("unsupported", "rejected"),
    ("missing", "blocked"), ("duplicate", "blocked"), ("foreign", "blocked"),
    ("overlap", "blocked"), ("truncated", "blocked"), ("empty", "blocked"),
])
def test_each_server_unit_requires_an_independent_model_verdict(case, expected):
    data, schema = review_contract(ROWS, EVIDENCE)
    view = data["outputs"][NAME]
    assert list(view["units"]) == ["sentence_0", "sentence_27", "sentence_32"]
    assert "".join(view["units"].values()) == TEXT
    claims = {key: [{"verdict": "CLEAR", "support_ids": ["evd_product"]}] for key in view["units"]}
    report = {"draft_fingerprint": data["draft_fingerprint"], "assessment": "REJECT" if case == "veto" else "APPROVE",
              "reviews": {NAME: {"atoms_complete": True, "output_fulfilled": True, "claims": claims}}}
    if case == "missing":
        del claims["sentence_0"]
    if case == "unsupported":
        claims["sentence_0"].append({"verdict": "UNSUPPORTED", "support_ids": []})
    if case == "foreign":
        claims["sentence_0"][0]["support_ids"] = ["foreign"]
    if case == "empty":
        claims["sentence_0"] = []
    if case == "overlap":
        claims["clause_18"] = claims["sentence_0"]
    raw = json.dumps(report)
    if case == "duplicate":
        raw = raw.replace('"sentence_0":', '"sentence_0": [], "sentence_0":')
    if case == "truncated":
        raw = raw[:-1]
    if case not in {"duplicate", "truncated"}:
        assert Draft202012Validator(schema).is_valid(report) == (expected != "blocked")
    auditor = AsyncMock(return_value=raw)
    decision = asyncio.run(review_positioning(auditor, SimpleNamespace(payload={"outputs": ROWS}), EVIDENCE))
    auditor.assert_awaited_once()
    assert decision["status"] == expected
    if case == "missing":
        assert decision["reason"] == "claim_text_coverage"
    if case == "unsupported":
        assert decision["findings"][0]["status"] == "UNSUPPORTED"


@pytest.mark.parametrize("count", [64, 65])
def test_long_owner_terms_fit_checkpoint_without_losing_text(count):
    from app.orchestration_runtime.serialization import bounded
    from tests.test_positioning_review_ranges import audit, supported

    text = " ".join(["а" * 59 + "."] * count)
    rows = [statement(text, name=name) for name in ("offer", "RTB")]
    decision, captured = audit(rows, {"evd_product": source(text)}, supported)
    assert decision["status"] == "verified"
    for view in captured["data"]["outputs"].values():
        assert "".join(view["units"].values()) == text
    bounded({"draft": rows, "verification": {"text": json.dumps(captured["report"])}, "decision": decision})


def test_historical_review_diagnostic_retains_known_contract_only():
    from app.module_execution.executors.rejections import positioning_rejection

    decision = {"status": "rejected", "assessment": "REJECT", "contract": "scoped_verdicts.v5"}
    assert positioning_rejection({"decision": decision})["contract_version"] == "scoped_verdicts.v5"
    decision["contract"] = "PRIVATE"
    assert "PRIVATE" not in json.dumps(positioning_rejection({"decision": decision}))
