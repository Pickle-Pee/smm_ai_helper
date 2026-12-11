"""Operating bounds use explicit user values and never forecast from historical performance."""
import pytest

from app.marketing_tools.strategy_resources import strategy_resource_limits


HISTORY = "Прошлый месяц по одному платному каналу: 24 000 ₽ расходов и 40 записей, из них 30 состоявшихся визитов."
REQUEST = "Построй план с бюджетом и критерием остановки."
BUDGET = "Бюджет: 60 000 ₽ на месяц."
WINDOWS = "Есть 20 дополнительных окон."


def test_booking_pilot_caps_spend_and_preserves_a_reserve():
    result = strategy_resource_limits("\n".join((REQUEST, BUDGET, WINDOWS)), actual_funnel=HISTORY)
    assert len(result) == 2
    assert "Свободные окна — 20" in result[0]
    assert "12000 ₽" in result[1] and "48000 ₽" in result[1]
    assert "не прогнозирует" in result[1]


@pytest.mark.parametrize("history", [
    None,
    "Прошлый месяц: 24 000 ₽ расходов и 40 записей, из них 55 состоявшихся визитов.",
    "Прошлый месяц: 24000 ₽ расходов и 0 записей.",
    "Прошлый месяц: 24000 USD расходов и 40 записей.",
])
def test_booking_pilot_does_not_infer_cost_from_missing_mixed_or_invalid_history(history):
    result = strategy_resource_limits("\n".join((REQUEST, BUDGET, WINDOWS)), actual_funnel=history)
    assert len(result) == 1
    assert "60000 ₽" in result[0] and "Свободные окна — 20" in result[0]
    assert "12000 ₽" not in result[0]


@pytest.mark.parametrize("message", [
    "\n".join((REQUEST, BUDGET, WINDOWS, "Доступно 12 окон.")),
    "\n".join((REQUEST, BUDGET, WINDOWS, "Бюджет: 30 000 ₽ на месяц.")),
    "\n".join(("Напиши готовый пост.", BUDGET, WINDOWS)),
])
def test_booking_pilot_does_not_guess_at_conflicting_or_unrequested_limits(message):
    assert not strategy_resource_limits(message, actual_funnel=HISTORY)


def test_weekly_work_and_visit_caps_are_ceilings():
    time = strategy_resource_limits("Предложи органический план на 8 недель при 3 часах в неделю.", calendar_weeks=8)
    assert len(time) == 1 and "3 ч в неделю" in time[0] and "24 ч" in time[0]
    visits = strategy_resource_limits(
        "Дай пилот двух каналов и воронку с учётом выездов.\n"
        "Бюджет: 20 000 ₽ на 8 недель.\nОграничения: Не более двух выездов в неделю."
    )
    assert len(visits) == 1 and "До 2 выездов" in visits[0] and "16 выездов" in visits[0]
    assert "учитываются отдельно" in visits[0]
