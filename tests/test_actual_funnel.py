import pytest

from app.marketing_tools.actual_funnel import FunnelMetric, analyze_actual_funnel, preserve_historical_funnel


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
        (FunnelMetric.COST_PER_LEAD, FunnelMetric.COST_PER_BOOKING, FunnelMetric.COST_PER_VISIT,
         FunnelMetric.COST_PER_SALE, FunnelMetric.LEAD_TO_BOOKING, FunnelMetric.BOOKING_TO_VISIT,
         FunnelMetric.VISIT_TO_SALE, FunnelMetric.LEAD_TO_SALE),
    )
    assert report[0].startswith("Фактические данные · март 2026")
    assert ["25 EUR", "50 EUR", "62.5 EUR", "125 EUR", "50%", "80%", "50%", "20%"] == [
        line.split(" — ")[1].split(" (")[0] for line in report[1:-1]
    ]


def test_past_webinar_uses_registration_attendance_and_purchases_in_one_cohort():
    report = analyze_actual_funnel(
        "Исходные метрики: Предыдущий поток: 250 регистраций на вводный вебинар, "
        "100 участников и 20 покупок от этих участников.",
        (FunnelMetric.REGISTRATION_TO_ATTENDANCE, FunnelMetric.ATTENDANCE_TO_PURCHASE,
         FunnelMetric.REGISTRATION_TO_PURCHASE),
    )
    assert report[1:4] == [
        "Явка зарегистрированных — 40% (100 ÷ 250 × 100%).",
        "Конверсия участника в покупку — 20% (20 ÷ 100 × 100%).",
        "Конверсия регистрации в покупку — 8% (20 ÷ 250 × 100%).",
    ]


def test_webinar_does_not_combine_objectives_or_purchase_cohorts():
    for text in (
        "Следующий поток: 250 регистраций, 100 участников",
        "Предыдущий поток: 250 регистраций, 100 участников и 20 покупок от других участников",
        "Предыдущий поток: 250 регистраций и 20 покупок от этих участников",
        "Предыдущий поток: 250 регистраций; 100 посетителей следующего вебинара",
        "Предыдущий поток: 250 регистраций, 100 записей и 30 визитов",
    ):
        report, = analyze_actual_funnel(text, (FunnelMetric.REGISTRATION_TO_ATTENDANCE,))
        assert "нужны фактические данные за один период" in report


def test_webinar_suspect_attendance_is_flagged():
    report = analyze_actual_funnel("Предыдущий поток: 50 регистраций, 100 участников",
                                  (FunnelMetric.REGISTRATION_TO_ATTENDANCE,))
    assert "уточните состав одной воронки" in report[1]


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


def test_comma_separated_stages_preserve_decimal_comma():
    report = analyze_actual_funnel(
        "Прошлый месяц: 24 000,50 ₽ расходов, 40 записей, 30 состоявшихся визитов.",
        (FunnelMetric.COST_PER_BOOKING, FunnelMetric.COST_PER_VISIT),
    )
    assert report[1:3] == [
        "Стоимость записи — 600.01 ₽ (24000.5 ₽ ÷ 40).",
        "Стоимость состоявшегося визита — 800.02 ₽ (24000.5 ₽ ÷ 30).",
    ]


def test_metric_specific_period_labels_do_not_combine_cohorts():
    for text in (
        "Факт, период: январь для расхода, февраль для записей; расход: 100 USD; записи: 4",
        "Период факта январь для расхода и февраль для записей: расход: 100 USD; записи: 4",
    ):
        report, = analyze_actual_funnel(text, (FunnelMetric.COST_PER_BOOKING,))
        assert "нужны фактические данные за один период" in report


def test_single_historical_periods_are_accepted():
    for text in (
        "Период факта март 2026: расход: 100 USD; записи: 4",
        "Факт, период: прошлые 8 недель; расход: 100 USD; записи: 4",
        "Факт, период: с 2026-03-01 по 2026-04-04; расход: 100 USD; записи: 4",
        "Факт, период: 2024-02-29; расход: 100 USD; записи: 4",
        "Прошлый квартал: расход: 100 USD; записи: 4",
    ):
        report = analyze_actual_funnel(text, (FunnelMetric.COST_PER_BOOKING,))
        assert report[1] == "Стоимость записи — 25 USD (100 USD ÷ 4)."


def test_labelled_periods_reject_invalid_iso_dates_or_reverse_order():
    for text in (
        "Факт, период: 2026-02-29; расход: 100 USD; записи: 4",
        "Факт, период: прошлые 0 недель; расход: 100 USD; записи: 4",
        "Факт, период: с 2026-03-01 по 2026-02-28; расход: 100 USD; записи: 4",
        "Период факта с 2026-04-31 по 2026-05-01: расход: 100 USD; записи: 4",
    ):
        report, = analyze_actual_funnel(text, (FunnelMetric.COST_PER_BOOKING,))
        assert "нужны фактические данные за один период" in report


def test_pilot_calculates_only_the_requested_transitions_of_one_estimate_cohort():
    report = analyze_actual_funnel(
        "Пилот за 8 недель: 16 запросов, 8 оценок стоимости, 4 оплаченных заказа среди этих 8 оценок.",
        (FunnelMetric.INQUIRY_TO_ESTIMATE, FunnelMetric.ESTIMATE_TO_PAID_ORDER),
    )
    assert len(report) == 4
    assert "50% (8 ÷ 16 × 100%)" in report[1]
    assert "50% (4 ÷ 8 × 100%)" in report[2]


def test_qualification_measurement_and_contract_are_separate_historical_stages():
    history = "За прошлые 8 недель: 25 обращений, 10 соответствовали требованиям, из них 5 замеров и 2 договора из этих замеров."
    cohort, metrics = preserve_historical_funnel("Покажи базовую воронку.\nИсходные метрики: " + history, None,
                                               (FunnelMetric.INQUIRY_TO_ESTIMATE,))
    assert cohort.endswith(history)
    assert metrics == (
        FunnelMetric.INQUIRY_TO_QUALIFIED_INQUIRY,
        FunnelMetric.QUALIFIED_INQUIRY_TO_MEASUREMENT,
        FunnelMetric.MEASUREMENT_TO_CONTRACT,
    )
    report = analyze_actual_funnel(cohort, metrics)
    assert "40% (10 ÷ 25 × 100%)" in report[1]
    assert "50% (5 ÷ 10 × 100%)" in report[2]
    assert "40% (2 ÷ 5 × 100%)" in report[3]


@pytest.mark.parametrize("stages", [
    "25 обращений, 10 соответствовали требованиям, 5 замеров, 2 договора",
    "25 обращений, 10 соответствовали требованиям, 5 замеров, 6 договоров из этих замеров",
    "25 обращений, 10 соответствовали требованиям, 5 замеров, 3 оценки стоимости, 2 договора из этих замеров",
    "25 обращений, 5 замеров, 2 договора из этих замеров",
])
def test_measurement_cohort_rejects_unlinked_mixed_and_inconsistent_counts(stages):
    history = "За прошлые 8 недель: " + stages
    assert preserve_historical_funnel(history, None, ()) == (None, ())


@pytest.mark.parametrize("pilot", [
    "Пилот за 8 недель: 16 запросов, 8 оценок стоимости, 4 оплаченных заказа среди этих 9 оценок.",
    "Пилот за 8 недель: 16 запросов, 8 оценок стоимости, 4 оплаченных заказа, 5 регистраций.",
    "Пилот за 8 недель: 16 запросов, 2 оценки стоимости, 4 оплаченных заказа.",
])
def test_pilot_rejects_mixed_inconsistent_or_unbound_following_stages(pilot):
    report = analyze_actual_funnel(pilot, (FunnelMetric.INQUIRY_TO_ESTIMATE, FunnelMetric.ESTIMATE_TO_PAID_ORDER))
    assert all(" × 100%" not in line for line in report)


@pytest.mark.parametrize(("history", "expected"), [
    ("Прошлые 8 недель: 10 входящих заявок, из них 3 соответствовали критериям. Источник заявок не размечен.",
     ("30% (3 ÷ 10 × 100%)",)),
    ("Прошлый месяц: 20 входящих лидов и 5 квалифицированных лидов.", ("25% (5 ÷ 20 × 100%)",)),
    ("За прошлые 8 недель: 20 входящих запросов, 8 квалифицированных, 2 заказа из этих 8.",
     ("40% (8 ÷ 20 × 100%)", "25% (2 ÷ 8 × 100%)")),
])
def test_qualified_cohort_survives_omitted_intent(history, expected):
    message = "План на 8 недель. Цель: 8 квалифицированных заявок.\nИсходные метрики: " + history
    cohort, metrics = preserve_historical_funnel(message, None, ())
    assert cohort in message
    report = analyze_actual_funnel(cohort, metrics)
    assert len(report) == len(expected) + 2
    assert all(value in line for value, line in zip(expected, report[1:-1]))
    assert "не прогнозирует" in report[-1]


@pytest.mark.parametrize("history", [
    "Следующие 8 недель: 10 заявок и 3 квалифицированные заявки.",
    "Прошлый месяц: 3 квалифицированные заявки.",
    "Прошлый месяц: 2 заявки и 3 квалифицированные заявки.",
    "Прошлый месяц: 10 заявок.\nПрошлый квартал: 3 квалифицированные заявки.",
    "Прошлый месяц: 10 заявок и 3 квалифицированные заявки.\n"
    "Прошлый квартал: 20 заявок и 6 квалифицированных заявок.",
    "За прошлые 8 недель: 20 входящих запросов, 8 квалифицированных, 2 заказа из этих 9.",
    "За прошлые 8 недель: 2 заказа, 20 входящих запросов, 8 квалифицированных.",
])
def test_qualification_requires_one_consistent_observed_cohort(history):
    assert preserve_historical_funnel(history, None, ()) == (None, ())


def test_qualification_uses_the_stated_stage_when_the_extracted_quote_includes_a_source_note():
    history = "Прошлые 8 недель: 10 входящих заявок, из них 3 соответствовали критериям."
    excerpt = history + " Источник заявок не размечен."
    cohort, metrics = preserve_historical_funnel(
        "Исходные метрики: " + excerpt, excerpt, (FunnelMetric.INQUIRY_TO_QUALIFIED_INQUIRY,),
    )
    assert cohort == history
    assert metrics == (FunnelMetric.LEAD_TO_QUALIFIED_LEAD,)
    assert "30% (3 ÷ 10 × 100%)" in analyze_actual_funnel(cohort, metrics)[1]


@pytest.mark.parametrize(("history", "expected"), [
    ("Последние 4 недели: 30 заявок и 12 пробных визитов по тем же заявкам. Продажи по этому набору неизвестны.",
     ("40% (12 ÷ 30 × 100%)",)),
    ("Прошлый месяц: 36 запросов на запись, 18 новых записей. Данных о состоявшихся визитах нет.",
     ("50% (18 ÷ 36 × 100%)",)),
    ("Прошлый квартал: 120 заявок на демо, 36 состоявшихся демо, из них 18 квалифицированных и 6 платных команд среди этих 18.",
     ("30% (36 ÷ 120 × 100%)", "50% (18 ÷ 36 × 100%)", "33.33% (6 ÷ 18 × 100%)")),
])
def test_additional_historical_transitions_preserve_explicit_cohorts(history, expected):
    cohort, metrics = preserve_historical_funnel("Исходные метрики: " + history, None, ())
    report = analyze_actual_funnel(cohort, metrics)
    assert len(report) == len(expected) + 2
    assert all(value in line for value, line in zip(expected, report[1:-1], strict=True))


def test_trial_booking_and_sale_transitions_survive_omitted_intent():
    history = "Прошлые 4 недели: 50 записей на пробное занятие, 30 посещений, 9 продаж среди этих посетителей"
    cohort, metrics = preserve_historical_funnel("Исходные метрики: " + history, None, ())
    assert metrics == (FunnelMetric.BOOKING_TO_VISIT, FunnelMetric.VISIT_TO_SALE)
    assert cohort.endswith(history)
    report = analyze_actual_funnel(cohort, metrics)
    assert "60% (30 ÷ 50 × 100%)" in report[1]
    assert "30% (9 ÷ 30 × 100%)" in report[2]

    for other in (history.replace("этих", "других"), history.replace("30 посещений, ", ""),
                  history.replace("30 посещений", "51 посещение")):
        assert preserve_historical_funnel(other, None, ()) == (None, ())


def test_demo_products_have_no_generic_lead_or_sale_substitutes():
    history = "Прошлый квартал: 120 заявок на демо, 36 состоявшихся демо, 18 квалифицированных демо и 6 платных команд среди этих 18."
    _, metrics = preserve_historical_funnel(history, history, (
        FunnelMetric.LEAD_TO_QUALIFIED_LEAD, FunnelMetric.LEAD_TO_SALE,
    ))
    assert metrics == (
        FunnelMetric.DEMO_REQUEST_TO_DEMO, FunnelMetric.DEMO_TO_QUALIFIED_DEMO,
        FunnelMetric.QUALIFIED_DEMO_TO_PAID_TEAM,
    )


def test_same_cohort_session_conversion_and_return_share_have_distinct_denominators():
    history = "Предыдущие 4 недели в этих городах: 2 000 сессий, 40 оплаченных заказов, 8 возвратов из этих заказов."
    metrics = (FunnelMetric.SESSION_TO_PAID_ORDER, FunnelMetric.PAID_ORDER_RETURN_RATE)
    cohort, recovered = preserve_historical_funnel("Исходные метрики: " + history, None, ())
    assert recovered == metrics
    report = analyze_actual_funnel(cohort, recovered)
    assert "2% (40 ÷ 2000 × 100%)" in report[1]
    assert "20% (8 ÷ 40 × 100%)" in report[2]

    invalid = history.replace("8 возвратов из этих заказов", "41 возврат из этих заказов")
    assert preserve_historical_funnel("Исходные метрики: " + invalid, None, ()) == (None, ())

def test_observed_weekday_check_average_and_gap_require_the_same_window():
    from app.marketing_tools.actual_funnel import comparable_weekday_checks

    goal = "Цель: Увеличить среднее число чеков по будням с 12:00 до 14:00 до 30 за следующий месяц."
    actual = "Исходные метрики: За 16 сопоставимых будних дней с 12:00 до 14:00 было 384 чеков."
    baseline, gap = comparable_weekday_checks(f"{goal}\n{actual}")
    assert "24 (384 / 16)" in baseline
    assert "— 6 в среднем" in gap
    assert comparable_weekday_checks(f"{goal}\n{actual.replace('12:00', '11:00')}") == ()
    assert comparable_weekday_checks(f"{goal}\n{actual}\n{actual}") == ()
