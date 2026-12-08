from app.marketing_tools.actual_funnel import FunnelMetric, analyze_actual_funnel


def test_original_dentistry_report_uses_actual_spend_and_separate_stages():
    report = analyze_actual_funnel(
        "Прошлый месяц по одному платному каналу: 24 000 ₽ расходов и 40 записей, из них 30 состоявшихся визитов.",
        (FunnelMetric.COST_PER_BOOKING, FunnelMetric.COST_PER_VISIT, FunnelMetric.BOOKING_TO_VISIT),
    )
    assert report[1:4] == [
        "Стоимость записи — 600 ₽ (24000 ₽ ÷ 40).",
        "Стоимость состоявшегося визита — 800 ₽ (24000 ₽ ÷ 30).",
        "Конверсия записи в визит — 75% (30 ÷ 40 × 100%).",
    ]


def test_language_school_preserves_currency_and_all_stage_conversions():
    report = analyze_actual_funnel(
        "Факт, период: март 2026; расход: 1000 EUR; заявки: 40; записи: 20; визиты: 16; продажи: 8",
        tuple(FunnelMetric),
    )
    assert report[0].startswith("Фактические данные · март 2026")
    assert ["25 EUR", "50 EUR", "62.5 EUR", "125 EUR", "50%", "80%", "50%", "20%"] == [
        line.split(" — ")[1].split(" (")[0] for line in report[1:-1]
    ]


def test_vehicle_service_zero_and_missing_denominators_are_distinct():
    report = analyze_actual_funnel(
        "Факт, период: март 2026; расход: 999.50 USD; записи: 0",
        (FunnelMetric.COST_PER_LEAD, FunnelMetric.COST_PER_BOOKING),
    )
    assert "999.5 USD" in report[0]
    assert "нужны фактические данные за один период: заявки" in report[1]
    assert "значение не определено: записи — 0" in report[2]


def test_forecast_missing_period_and_mixed_periods_do_not_compute():
    for text in (
        "Прогноз: 100 USD расходов и 4 записи",
        "Расход: 100 USD; записи: 4",
        "Факт, период: март; расход: 100 USD; Факт, период: апрель; записи: 4",
    ):
        report, = analyze_actual_funnel(text, (FunnelMetric.COST_PER_BOOKING,))
        assert "нужны фактические данные за один период" in report


def test_inconsistent_cohort_does_not_compute():
    report = analyze_actual_funnel(
        "Факт, период: март; расход: 100 USD; заявки: 4; записи: 5",
        (FunnelMetric.COST_PER_BOOKING,),
    )
    assert "уточните состав одной воронки" in report[1]
