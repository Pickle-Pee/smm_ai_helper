"""Verify numbered offer binding and the independent review boundary."""
import asyncio

import pytest

from app.module_execution.executors.positioning_strategy import numbered_product_hierarchy
from tests.test_positioning_dynamic_review import (
    ModuleId, PositioningExecutor, SelectionModel, fact, request, run_review, verification_inputs,
)


@pytest.mark.parametrize("offer", [
    "Сканер LaserBox 470 с ручной регулировкой контраста.",
    "Выполняем печать на бумаге плотностью до 140 г/м².",
    "Реставрация досок шириной 40–90 см.",
    "В комплект входят 23 сменные насадки.",
    "Мелкосерийная резка партий от 80 заготовок.",
    "При наличии охлаждения принимаем до 42 контейнеров за смену.",
])
def test_complete_owner_offer_reaches_review(offer):
    job = request(ModuleId.POSITIONING, facts=(
        fact("product", offer), fact("target_or_target_hypothesis", "Закупщики"), fact("product_truth", offer),
    ), outputs=("message_hierarchy", "offer", "RTB"))
    result = asyncio.run(PositioningExecutor(model_call=SelectionModel(), support_selection_wire=True,
        strategy_selection=True, provider_schema_projection=True).execute(job))
    rows = {row["output_name"]: dict(row) for row in result.payload["outputs"]}
    evidence = verification_inputs(job)
    assert rows["offer"]["text"] == rows["RTB"]["text"] == offer
    hierarchy = rows["message_hierarchy"]
    assert f"«{offer}»" in hierarchy["text"]
    assert {evidence[key]["role"] for key in hierarchy["evidence_ids"]} == {"product_identity", "product_truth"}
    decision, capture = run_review(list(rows.values()), evidence)
    assert capture["data"]["outputs"]["message_hierarchy"]["audit_scope"] == "authorized_prospective_proposal"
    assert decision["status"] == "verified"


@pytest.mark.parametrize(("identity", "truth"), [
    ("Набор содержит 18 образцов.", "Набор содержит 24 образца."),
    ("Реставрация керамической посуды.", "Реставрация керамической посуды."),
    ("Гарантируем рост продаж на 75%.", "Гарантируем рост продаж на 75%."),
])
def test_bound_numeric_hierarchy_does_not_promote_unsupported_offers(identity, truth):
    assert numbered_product_hierarchy({
        "owner:identity": {"role": "product_identity", "text": identity},
        "owner:truth": {"role": "product_truth", "text": truth},
    }) is None
