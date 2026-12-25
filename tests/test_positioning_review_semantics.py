"""Independent scoped-verdict cases, including exact terms with distinct authority."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from jsonschema import Draft202012Validator

from app.module_execution.executors import PositioningExecutor
from app.module_registry import ModuleId
from app.orchestration_runtime.claim_verification import review_positioning, verification_inputs
from app.orchestration_runtime.errors import RuntimeContractError
from app.orchestration_runtime.serialization import bounded, result_to_json
from app.orchestration_runtime.service import GraphExecutionService
from tests.test_module_executors import fact, request
from tests.test_positioning_review_ranges import audit, source, statement, supported
from tests.test_positioning_support_selection import SelectionModel


@pytest.mark.parametrize("text,original,change", [
    ("До 16 чел. в группе, в т. ч. сопровождающие.", "16", "17"),
    ("Монтаж займёт 2–4 рабочих дня, если согласована смета.", "2–4", "2–3"),
    ("Доставка — 2,75 € за кг. Минимальный заказ — 34,90 €.", "2,75", "2,76"),
    ("Скидка 4.5% на первую партию; комиссия 3% оплачивается отдельно.", "4.5%", "4.5 п.п."),
    ("В цену входят схема, замер и настройка, но выезд за город оплачивается отдельно.",
     "оплачивается отдельно", "бесплатен"),
    ("If the invoice is settled today, packing is included but dispatch costs $20.", "$20", "$21"),
])
def test_exact_terms_and_changed_hypothesis(text, original, change):
    evidence = {"evd_product": source(text)}
    decision, capture = audit([statement(text)], evidence, supported)
    assert decision["status"] == "verified"
    assert "".join(capture["data"]["outputs"]["offer"]["units"].values()) == text
    altered = {**statement(text.replace(original, change)), "kind": "HYPOTHESIS"}
    decision, _ = audit([altered], evidence, supported)
    assert decision["status"] == "rejected"


@pytest.mark.parametrize("extra,expected", [
    ("Монтаж входит в цену.", "verified"),
    ("Монтаж оплачивается отдельно.", "rejected"),
])
def test_positive_rtb_cannot_attribute_a_contradictory_demo_to_owner_terms(extra, expected):
    text = "Монтаж входит в цену."
    evidence = {"terms": source(text), "demo": source(extra, role="demonstration")}
    row = statement(text, name="RTB", ids=("terms", "demo"))
    decision, capture = audit([row], evidence, supported)
    Draft202012Validator(capture["schema"]).validate(capture["report"])
    assert decision["status"] == expected
    assert {s["evidence_id"] for s in decision["reviews"][0]["claims"][0]["support"]} == {"terms", "demo"}


@pytest.mark.parametrize("last", ["CLEAR", "UNSUPPORTED"])
def test_many_premises_in_one_unit_fit_durable_checkpoint(last):
    count = 38
    text = " ".join(f"По заказу №{i} в стоимость включены упаковка, маркировка и доставка до регионального склада заказчика."
                    for i in range(count))
    invocation = request(ModuleId.POSITIONING, outputs=("offer", "RTB"), facts=(
        fact("product", "Комплектация"), fact("target_or_target_hypothesis", "Оптовые покупатели"),
        fact("product_truth", text),
    ))
    model = SelectionModel()
    result = asyncio.run(PositioningExecutor(model_call=model, support_selection_wire=True,
        strategy_selection=True, provider_schema_projection=True).execute(invocation))
    evidence = verification_inputs(invocation)

    def separate(report, data):
        supported(report, data)
        for view in report["reviews"].values():
            unit, = view["claims"]["whole"]
            view["claims"]["whole"] = [dict(unit) for _ in range(count)]
        report["reviews"]["offer"]["claims"]["whole"][-1]["verdict"] = last

    decision, captured = audit(list(result.payload["outputs"]), evidence, separate)
    Draft202012Validator(captured["schema"]).validate(captured["report"])
    # Even the byte count is within the verifier's output-token budget.
    raw = json.dumps(captured["report"], separators=(",", ":"))
    assert len(raw.encode()) <= 8000
    assert decision["status"] == ("verified" if last == "CLEAR" else "rejected")
    checkpoint = {"draft": {"result": result_to_json(result), "evidence": evidence},
                  "generation": {"text": json.dumps(model.last_payload)},
                  "verification": {"text": raw}}
    row = SimpleNamespace(state="verifying", checkpoint=bounded(checkpoint))
    session = MagicMock()
    session.get = AsyncMock(return_value=row)
    sessions = MagicMock()
    sessions.return_value.__aenter__.return_value = session

    def save(value):
        service = GraphExecutionService(sessions, executors=None)
        service._active = AsyncMock(return_value=True)
        asyncio.run(service.record_verification(SimpleNamespace(job_id="job"), value))

    save(decision)
    saved = bounded(row.checkpoint)
    assert saved["decision"]["auditor_reviews"] == captured["report"]["reviews"]
    assert saved["decision"]["findings"] == decision["findings"]
    assert row.state == decision["status"]
    assert len(model.calls) == 1
    if last == "CLEAR":
        replay = AsyncMock(return_value=saved["verification"]["text"])
        restored = asyncio.run(review_positioning(replay, result, saved["draft"]["evidence"]))
        assert restored == decision
        save(restored)
        assert row.checkpoint == saved
        decision["reviews"][0]["claims"][0]["span"] = "changed"
        with pytest.raises(RuntimeContractError, match="verified decision changed"):
            save(decision)
