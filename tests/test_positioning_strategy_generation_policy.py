"""Generation guidance and existing guards for the failed course sections."""
import asyncio

import pytest

from app.module_execution.executors import ExecutorOutputError, PositioningExecutor
from app.module_registry import ModuleId
from tests.test_module_executors import fact, request
from tests.test_positioning_support_selection import SelectionModel, qualitative, sourced


TRUTH = (
    "Курс ФотоСтарт длится 6 недель. Участники выполняют практические задания "
    "и получают письменную обратную связь. Для занятий не требуется профессиональное оборудование."
)
FACTS = (
    fact("product", "Курс мобильной фотографии ФотоСтарт"),
    fact("target_or_target_hypothesis", "Начинающие взрослые"),
    fact("product_truth", TRUTH),
)


@pytest.mark.parametrize("name,text", [
    ("demand_context", "Аудитория стремится улучшить навыки, без желания или возможности приобретать профессиональное оборудование."),
    ("value_proposition", "Курс даёт навыки, не требуя профессионального оборудования."),
    ("differentiation", "Курс полностью работоспособен на смартфоне без необходимости профессиональной техники."),
    ("positioning_statement", "Курс помогает улучшить снимки без покупки профессионального оборудования."),
])
def test_observed_equipment_paraphrases_still_fail_before_verification(name, text):
    model = SelectionModel(lambda payload, _: payload["outputs"][name].update(text=qualitative(text)))
    with pytest.raises(ExecutorOutputError):
        asyncio.run(PositioningExecutor(model_call=model, support_selection_wire=True).execute(
            request(ModuleId.POSITIONING, facts=FACTS, outputs=(name,))))
    assert len(model.calls) == 1


def test_closed_strategy_choices_do_not_turn_verbatim_product_terms_into_unsupported_assurances():
    product = "Первичная консультация и профессиональная гигиена по записи."
    facts = (
        fact("product", product),
        fact("target_or_target_hypothesis", "Взрослые 25–55 лет из ближайших районов, которые ищут плановый визит."),
        fact("product_truth", product),
    )
    names = ("category", "value_proposition", "message_hierarchy", "offer", "RTB")

    def select(payload, data):
        aliases = data["positioning_support_selection_catalog"]["evidence"]
        for name in names[:-2]:
            options = data["positioning_strategy_selection"][name]
            # Prefer the exact product name when the schema offers it inside new prose.
            key = next((key for key, choice in options.items()
                        if "профессиональная гигиена" in choice["text"]), next(iter(options)))
            row = payload["outputs"][name]
            row["text"]["value"] = key
            for alias, evidence_id in aliases.items():
                if evidence_id in options[key]["required_source_ids"]:
                    row["evidence_support"][alias] = True

    model = SelectionModel(select)
    result = asyncio.run(PositioningExecutor(model_call=model, support_selection_wire=True,
        strategy_selection=True, provider_schema_projection=True).execute(
        request(ModuleId.POSITIONING, facts=facts, outputs=names)))

    rows = {row["output_name"]: row for row in result.payload["outputs"]}
    assert rows["offer"]["text"] == rows["RTB"]["text"] == product
    assert all("профессиональная гигиена" not in rows[name]["text"] for name in names[:-2])
    assert len(model.calls) == 1


def test_neutral_strategy_and_exact_terms_reach_canonical_without_relaxing_guards():
    names = ("demand_context", "value_proposition", "differentiation", "positioning_statement", "offer", "RTB")
    angle = "Проверить, какие ситуации заставляют аудиторию искать альтернативу текущему выбору."

    def select(payload, data):
        for name in names[:4]:
            payload["outputs"][name]["text"] = qualitative(angle)
        truth_key = next(key for key, source in data["positioning_product_sources"].items()
                         if source["category"] == "product_truth")
        payload["outputs"]["offer"]["text"] = sourced(truth_key)

    model = SelectionModel(select)
    result = asyncio.run(PositioningExecutor(model_call=model, support_selection_wire=True).execute(
        request(ModuleId.POSITIONING, facts=FACTS, outputs=names)))
    rows = {row["output_name"]: row for row in result.payload["outputs"]}
    assert all(rows[name]["text"] == angle for name in names[:4])
    assert rows["offer"]["text"] == rows["RTB"]["text"] == TRUTH
    assert rows["offer"]["evidence_ids"] == rows["RTB"]["evidence_ids"]
    instruction = model.calls[0]["instruction"]
    assert "demand_context describes a need to investigate" in instruction
    assert "not a promise that the product" in instruction
    assert "differentiation proposes a comparison to validate" in instruction
    assert "positioning_statement\nrecommends an angle" in instruction
    assert "Keep equipment conditions in the exact SOURCE offer or RTB" in instruction
    assert "HYPOTHESIS and RECOMMENDATION do\nnot authorize new product properties" in instruction
    assert len(model.calls) == 1
