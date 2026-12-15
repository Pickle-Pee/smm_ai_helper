"""Verify numbered offer binding and the independent review boundary."""
import asyncio

import pytest

from app.module_execution.executors.positioning_strategy import bound_offer_choices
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
    ), outputs=("message_hierarchy", "positioning_statement", "offer", "RTB"))
    result = asyncio.run(PositioningExecutor(model_call=SelectionModel(), support_selection_wire=True,
        strategy_selection=True, provider_schema_projection=True).execute(job))
    rows = {row["output_name"]: dict(row) for row in result.payload["outputs"]}
    evidence = verification_inputs(job)
    assert rows["offer"]["text"] == rows["RTB"]["text"] == offer
    hierarchy = rows["message_hierarchy"]
    assert f"«{offer}»" in hierarchy["text"]
    assert {evidence[key]["role"] for key in hierarchy["evidence_ids"]} == {"product_identity", "product_truth"}
    statement = rows["positioning_statement"]
    assert f"«{offer}»" in statement["text"] and "«Закупщики»" in statement["text"]
    assert {evidence[key]["role"] for key in statement["evidence_ids"]} == {
        "product_identity", "product_truth", "audience",
    }
    decision, capture = run_review(list(rows.values()), evidence)
    assert capture["data"]["outputs"]["positioning_statement"]["audit_scope"] == "authorized_prospective_proposal"
    wrong_binding = {**statement, "evidence_ids": [
        key for key in statement["evidence_ids"] if evidence[key]["role"] != "audience"
    ]}
    _, unbound_review = run_review([wrong_binding], evidence)
    assert unbound_review["data"]["outputs"]["positioning_statement"]["audit_scope"] == "free_prose"
    assert capture["data"]["outputs"]["message_hierarchy"]["audit_scope"] == "authorized_prospective_proposal"
    assert decision["status"] == "verified"


@pytest.mark.parametrize(("identity", "truth"), [
    ("Набор содержит 18 образцов.", "Набор содержит 24 образца."),
    ("Реставрация керамической посуды.", "Реставрация керамической посуды."),
    ("Гарантируем рост продаж на 75%.", "Гарантируем рост продаж на 75%."),
])
def test_bound_numeric_hierarchy_does_not_promote_unsupported_offers(identity, truth):
    assert bound_offer_choices({
        "owner:identity": {"role": "product_identity", "text": identity},
        "owner:truth": {"role": "product_truth", "text": truth},
    }) == {}



@pytest.mark.parametrize("offer,audience", [
    ("Выездная поверка манометров.", "B2B-подрядчики без собственной лаборатории."),
    ("Обучение работе с картой.", "Группы до 8 слушателей."),
    ("Оцифровка семейных архивов.", "Волонтёры местных музеев с опытом до 2 лет."),
])
def test_positioning_preserves_complete_numbered_audience_label(offer, audience):
    job = request(ModuleId.POSITIONING, facts=(
        fact("product", offer), fact("target_or_target_hypothesis", audience), fact("product_truth", offer),
    ), outputs=("positioning_statement",))
    result = asyncio.run(PositioningExecutor(model_call=SelectionModel(), support_selection_wire=True,
        strategy_selection=True, provider_schema_projection=True).execute(job))
    row, = result.payload["outputs"]
    assert f"«{offer}»" in row["text"]
    assert f"«{audience.removesuffix('.')}»" in row["text"]
    evidence = verification_inputs(job)
    _, capture = run_review([dict(row)], evidence)
    assert capture["data"]["outputs"]["positioning_statement"]["audit_scope"] == "authorized_prospective_proposal"


@pytest.mark.parametrize("offer", [
    "Первичная консультация и профессиональная гигиена по записи.",
    "Профессиональная уборка офисов после ремонта.",
    "Professional photography for independent retailers.",
])
def test_sourced_service_label_can_form_a_concrete_message_hierarchy(offer):
    job = request(ModuleId.POSITIONING, facts=(
        fact("product", offer), fact("target_or_target_hypothesis", "Посетители"), fact("product_truth", offer),
    ), outputs=("message_hierarchy",))
    result = asyncio.run(PositioningExecutor(model_call=SelectionModel(), support_selection_wire=True,
        strategy_selection=True, provider_schema_projection=True).execute(job))
    row, = result.payload["outputs"]
    assert f"«{offer.removesuffix('.')}»" in row["text"]
    evidence = verification_inputs(job)
    _, capture = run_review([dict(row)], evidence)
    assert capture["data"]["outputs"]["message_hierarchy"]["audit_scope"] == "authorized_prospective_proposal"


@pytest.mark.parametrize("offer,audience", [
    ("Курс черчения с проверкой работ по вечерам.", "Студенты, готовящие портфолио."),
    ("Поверка манометров с выездом по расписанию.", "B2B-подрядчики без собственной лаборатории."),
    ("Печать этикеток от 90 экземпляров по готовому макету.", "Владельцы малых магазинов."),
])
def test_fallback_proposals_use_the_complete_offer_and_audience(offer, audience):
    outputs = ("value_proposition", "positioning_statement", "differentiation", "points_of_difference", "USP_directions")
    job = request(ModuleId.POSITIONING, facts=(
        fact("product", offer), fact("target_or_target_hypothesis", audience), fact("product_truth", offer),
    ), outputs=outputs)
    result = asyncio.run(PositioningExecutor(model_call=SelectionModel(), support_selection_wire=True,
        strategy_selection=True, provider_schema_projection=True).execute(job))
    rows = [dict(row) for row in result.payload["outputs"]]
    evidence = verification_inputs(job)
    for row in rows:
        assert f"«{offer}»" in row["text"] and f"«{audience.removesuffix('.')}»" in row["text"]
        assert {evidence[source]["role"] for source in row["evidence_ids"]} == {
            "product_identity", "product_truth", "audience",
        }
    _, captured = run_review(rows, evidence)
    assert {view["audit_scope"] for view in captured["data"]["outputs"].values()} == {"authorized_prospective_proposal"}
    wrong_binding = {**rows[0], "evidence_ids": [
        key for key in rows[0]["evidence_ids"] if evidence[key]["role"] != "product_truth"
    ]}
    _, captured = run_review([wrong_binding], evidence)
    view, = captured["data"]["outputs"].values()
    assert view["audit_scope"] == "free_prose"


def test_new_and_durable_value_proposals_keep_exact_binding_and_independent_veto():
    offer = "Ремонт аудиотехники по записи."
    need = "которые заняты до 18 часов"
    job = request(ModuleId.POSITIONING, facts=(
        fact("product", offer), fact("product_truth", offer),
        fact("target_or_target_hypothesis", f"Сотрудники, {need}"), fact("customer_job_or_need", need),
    ), outputs=("value_proposition",))
    result = asyncio.run(PositioningExecutor(model_call=SelectionModel(), support_selection_wire=True,
        strategy_selection=True, provider_schema_projection=True).execute(job))
    row, = result.payload["outputs"]
    evidence = verification_inputs(job)
    assert row["text"].count(need) == 1
    for version in (7, 8):
        choice = bound_offer_choices(evidence, statement_version=version)["value_proposition"]
        proposal = {**row, "text": choice["text"], "evidence_ids": choice["required_source_ids"]}
        _, capture = run_review([proposal], evidence)
        assert capture["data"]["outputs"]["value_proposition"]["audit_scope"] == "authorized_prospective_proposal"
        unbound = {**proposal, "evidence_ids": [key for key in proposal["evidence_ids"]
                                               if evidence[key]["role"] != "customer_need"]}
        _, capture = run_review([unbound], evidence)
        assert capture["data"]["outputs"]["value_proposition"]["audit_scope"] == "free_prose"

        def reject_value(report, _data):
            report["reviews"]["value_proposition"]["output_fulfilled"] = False

        decision, _ = run_review([proposal], evidence, reject_value)
        assert decision["status"] == "blocked"
