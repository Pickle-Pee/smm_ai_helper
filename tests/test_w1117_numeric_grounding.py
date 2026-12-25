"""Independent numerical probes on supplied evidence and generated assertions."""
from decimal import Inexact, localcontext

import pytest

from app.marketing_copilot.mentor_contracts import MentorGeneration
from app.marketing_copilot.mentor_grounding import MentorGroundingError
from app.marketing_copilot.mentor_metrics import analyze_metrics
from app.marketing_tools.actual_funnel import FunnelMetric, analyze_actual_funnel
from app.module_execution.executors import ExecutorOutputError
from app.module_execution.executors.common import OutputFailureStage, StatementSemanticsError
from app.module_execution.executors.intelligence_common import require_supported_numbers
from app.module_registry import ModuleId
from tests.test_mentor_quantity_grounding import generation, packet, validate_answer_quantities
from tests.test_module_executors import fact, request
from tests.test_strategy_intelligence import IntelligenceModel, market_facts, run, valid_request


@pytest.mark.parametrize("source,fragment", [
    ("110 продаж", "10 продаж"),
    ("До 1 800 заявок", "800 заявок"),
    ("Бюджет 50 000 ₽", "Бюджет 50"),
    ("Маржа 12,5%", "Маржа 12"),
    ("ROI 3.75%", "ROI 3."),
    ("Скидка 10–20%", "20%"),
    ("Прогноз продаж на март — 30 заявок.", "30 заявок."),
    ("Выручка 300 ₽ при полной загрузке.", "Выручка 300 ₽"),
    ("Five hundred leads.", "hundred leads."),
    ("Budget supplied: 50 EUR", "50 EUR"),
    ("Не подтверждено. 100 продаж", "100 продаж"),
    ("Forecast: 100 sales", "100 sales"),
    ("100 sales. Preliminary forecast only.", "100 sales."),
])
def test_number_cannot_be_cut_out_of_its_assertion(source, fragment):
    require_supported_numbers(source, (source,))
    with pytest.raises(StatementSemanticsError):
        require_supported_numbers(fragment, (source,))


@pytest.mark.parametrize("text", [
    "Привлечём сорок лидов.",
    "Ожидаем восемь заявок.",
    "Конверсия вырастет на пять процентных пунктов.",
    "Доступно шесть свободных мест.",
    "Бюджет — миллион рублей.",
    "Reserve two slots.",
    "Acquire six new leads.",
])
def test_unsourced_business_quantities_in_mentor(text):
    with pytest.raises(MentorGroundingError):
        validate_answer_quantities(MentorGeneration.model_validate_json(generation(text)), packet())


@pytest.mark.parametrize("module", [ModuleId.MARKET_ANALYSIS, ModuleId.VIRTUAL_CMO, ModuleId.EXPERIMENTS])
@pytest.mark.parametrize("text", ["Конверсия вырастет на пять процентных пунктов.", "Acquire six new leads."])
def test_unsourced_business_quantities_in_executor_prose(module, text):
    model = IntelligenceModel(use_parents=True)
    with pytest.raises(ExecutorOutputError) as err:
        run(valid_request(module), lambda p, _: p["outputs"][0].update(text=text), model=model)
    assert err.value.stage == OutputFailureStage.STATEMENT_SEMANTICS_INVALID
    assert len(model.calls) == 1


@pytest.mark.parametrize("size", ["У нас 39 клиентов.", "У нас три клиента."])
@pytest.mark.parametrize("cite_external", [False, True])
def test_internal_count_cannot_size_market_even_beside_unrelated_external_source(size, cite_external):
    product, external = market_facts()
    req = request(ModuleId.MARKET_ANALYSIS, outputs=("market_size_if_supported",),
                  facts=(product, external, fact("existing_customers", size)))

    def select(raw, data):
        keys = {"existing_customers", "market_sources"} if cite_external else {"existing_customers"}
        ids = [row["evidence_id"] for row in data["local_evidence"] if row["input_key"] in keys]
        assert len(ids) == len(keys)
        raw["outputs"][0].update(text=size, kind="HYPOTHESIS", evidence_ids=ids)

    model = IntelligenceModel()
    with pytest.raises(ExecutorOutputError):
        run(req, select, model=model)
    assert len(model.calls) == 1


@pytest.mark.parametrize("low_precision", [False, True])
def test_mentor_matches_observed_metric_rounding_and_isolates_decimal_context(low_precision):
    # 201 kopecks / 2 leads = 100.5 kopecks. Round the final tie to 101.
    with localcontext() as ctx:
        if low_precision:
            ctx.prec = 3
            ctx.traps[Inexact] = True
        report = analyze_metrics("Расход: 2,01 ₽; Заявки: 2; Продажи: 1; Период: март")
    assert report["calculations"] == {
        "cost_per_lead": "1.01 RUB", "cost_per_sale": "2.01 RUB", "lead_to_sale_conversion": "50%",
    }


@pytest.mark.parametrize("low_precision", [False, True])
def test_actual_funnel_matches_observed_metric_rounding_and_isolates_decimal_context(low_precision):
    with localcontext() as ctx:
        if low_precision:
            ctx.prec = 3
            ctx.traps[Inexact] = True
        report = analyze_actual_funnel(
            "Факт, период: март 2026; расход: 2,01 ₽; заявки: 2; продажи: 1",
            (FunnelMetric.COST_PER_LEAD, FunnelMetric.LEAD_TO_SALE),
        )
    assert "1.01 ₽" in report[1]
    assert "50%" in report[2]


@pytest.mark.parametrize("source", [
    "Предоставлено: Бюджет 200 €.",
    "Условия программы. Бюджет 200 €.",
    "Бюджет 200 €. Срок уточняется.",
    "Условия программы.\r\nБюджет 200 €.\r\nСрок уточняется.",
])
def test_complete_numeric_statement_retains_exact_authority(source):
    require_supported_numbers("Бюджет 200 €.", (source,))
