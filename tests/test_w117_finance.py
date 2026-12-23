"""Literal revisions replace facts, never silently reusing a different scope."""
import asyncio
from unittest.mock import AsyncMock

import pytest

from app.marketing_tools.lead_funnel import LeadFunnelCalculator
from app.marketing_tools.observed_metrics import ObservationsNeeded
from app.services.chat_response_service import _local_calculation
from tests.test_w113_finance import chat


def turns(*inputs):
    return [turn for text in inputs for turn in (
        {"role": "user", "text": text}, {"role": "assistant", "text": "Итог 98765."},
    )]


AOV = "Средний чек: выручка 30000 ₽, 20 заказов."
CPL = "CPL: расход 9000 ₽, 60 лидов."
RATE = "Конверсия: 100 заявок, 12 продаж."
DAILY = "CPL: расход 9000 ₽ за 10 рабочих дней, 6 лидов в рабочий день."


@pytest.mark.parametrize("old,new,expected", [
    ("Посчитай CPL. Общий расход 9000 ₽. Получали 6 лидов в рабочий день. "
     "Число рабочих дней в отчёте не указано.", "Уточняю. " + DAILY, "9000/60 = 150 ₽"),
    (AOV, "Уточняю: средний чек в марте, выручка 12000 ₽, 15 заказов.", "12000/15 = 800 ₽"),
    (AOV, "Исправление: 15 заказов.", "30000/15 = 2000 ₽"),
    (AOV, "Поправка: выручка 24000 ₽. Средний чек?", "24000/20 = 1200 ₽"),
    (CPL, "Поправка: расход 6000 ₽.", "6000/60 = 100 ₽"),
    (CPL, "Исправляю: 30 лидов. Посчитай CPL.", "9000/30 = 300 ₽"),
    (RATE, "Уточняю, 120 заявок.", "12/120 × 100 = 10%"),
    (RATE, "Поправка: 7 продаж. Конверсия?", "7/100 × 100 = 7%"),
    (RATE, "Уточняю. Конверсия: из когорты Б 80 заявок, из них 4 продажи.", "4/80 × 100 = 5%"),
    (DAILY, "Исправление: CPL: расход 8000 ₽ за 5 рабочих дней, 8 лидов в рабочий день.", "8000/40 = 200 ₽"),
    (CPL, "Уточняю. 4 оплаты из 16 диалогов.", "4/16 × 100 = 25%"),
    ("Средний чек в феврале: 1000 ₽ выручки, 4 заказа.",
     "Поправка: Средний чек в марте: 3600 ₽ выручки, 6 заказов.", "3600/6 = 600 ₽"),
])
def test_explicit_replacement_on_direct_and_both_chats(old, new, expected):
    direct = LeadFunnelCalculator().calculate_message(new, previous=old)
    assert expected in direct.rows[0][1]
    history = turns(old)
    assert expected in chat(new, history)
    assert expected in chat(new, [*history, {"role": "user", "text": new}], workspace=False)


@pytest.mark.parametrize("history,new,expected", [
    ((AOV, "Поправка: 15 заказов."), "Исправление: выручка 12000 ₽.", "12000/15 = 800 ₽"),
    ((AOV, "Поправка: 15 заказов.", "Исправление: выручка 12000 ₽."), "Средний чек?", "12000/15 = 800 ₽"),
    ((CPL, "Поправка: 45 лидов."), "Уточняю. Расход 4500 ₽.", "4500/45 = 100 ₽"),
    ((RATE, "Поправка: 120 заявок."), "Исправляю: 6 продаж.", "6/120 × 100 = 5%"),
    ((RATE, "Уточняю: 80 заявок."), "Конверсия?", "12/80 × 100 = 15%"),
])
def test_successive_edits_retain_only_latest_literal_per_role(history, new, expected):
    assert expected in chat(new, turns(*history))


@pytest.mark.parametrize("old,new", [
    (RATE, "Поправка: 12 продаж из другой когорты."),
    (RATE, "Уточняю: в апреле только 4 продажи."),
    (RATE, "Исправление: 25 заявок когорты Б. Конверсия?"),
    (RATE, "Уточняю. Когорта Б."),
    (CPL, "Поправка: расход 500 USD."),
    (CPL, "Исправление: не 60, а 35."),
    (CPL, "Уточняю: 15 лидов ежедневно."),
    (CPL, "Поправка: потратили около 3000 ₽."),
    (CPL, "Уточняю: 30 заявок."),
    (DAILY, "Поправка: 30 лидов. CPL?"),
    (DAILY, "Уточняю: за 7 календарных дней."),
    (AOV, "Исправление: период теперь май."),
    (AOV, "Уточняю: 10 заказов в другом филиале."),
    (AOV, "Поправка: 0 заказов."),
    (AOV, "Поправка: 10 заказов, 15 заказов."),
])
def test_incomplete_or_rebased_edits_stay_local_and_invalidate_old_basis(old, new):
    assert "=" not in chat(new, turns(old))
    followup = old.split(":")[0] + "?"
    assert "=" not in chat(followup, turns(old, new))


@pytest.mark.parametrize("suffix", [
    "Исправление: это только 60.",
    "Поправка: за другой период.",
    "Уточняю. Продажи по другой когорте.",
])
def test_embedded_amendment_never_leaves_old_conversion_intact(suffix):
    text = RATE + " " + suffix
    with pytest.raises(ObservationsNeeded):
        LeadFunnelCalculator().calculate_message(text)
    assert "=" not in chat(text)


def test_no_crossing_unrelated_or_truncated_user_turns():
    assert "=" not in chat("Средний чек?", turns(AOV, "Забудь числа.", "Поправка: 12 заказов."))
    assert "=" not in chat("Средний чек?", turns(AOV, "Поправка: 12 заказов." + " " * 600))
    assert _local_calculation("Уточняю: мука фасуется по 1 кг, стоимость 85 ₽.", turns("Напиши пост.")) is None
    assert _local_calculation("Поправка: напиши пост о 20 заказах.", turns(AOV)) is None


def test_workspace_direct_uses_scoped_user_revisions(monkeypatch):
    from app.marketing_copilot import api_service
    from app.marketing_copilot.contracts import IntentKind
    from tests.test_copilot_api import ExecuteRequest, FakeInterpretationStore, analyzer, build_production_copilot_api, queue
    from tests.test_copilot_application import intent_model

    monkeypatch.setattr(api_service, "workspace_dialogue_enabled", lambda: True)
    monkeypatch.setattr(api_service, "check_provider_admission", AsyncMock())
    api = build_production_copilot_api(intent_model=intent_model(IntentKind.LEAD_FUNNEL_CALCULATION),
                                       sessions=None, queue=queue(), analyzer=analyzer())
    api.interpretations = FakeInterpretationStore()
    history = tuple({"kind": "DIRECT_RESULT", "user": text, "assistant": "98765"}
                    for text in (CPL, "Поправка: 45 лидов."))
    payload = ExecuteRequest(request_key="correct", message="Исправление: расход 4500 ₽. CPL?")
    result = asyncio.run(api._execute_claimed(None, 1, (), payload, 0, workspace_scope={}, dialogue=history))
    assert result.kind == "DIRECT_RESULT"
    assert result.calculation.outputs["CPL"] == "4500/45 = 100 ₽"


@pytest.mark.parametrize("old,new,expected", [
    (CPL, "Уточняю. Расход 5000 ₽ за 10 рабочих дней, 5 лидов в рабочий день.", "5000/50 = 100 ₽"),
    (RATE, "Уточняю. Конверсия: 4 оплаты из 16 диалогов.", "4/16 × 100 = 25%"),
    ("CPL: 1500 ₽, 15 лидов.", "Поправка: расход 3000 ₽.", "3000/15 = 200 ₽"),
])
def test_restated_totals_can_reuse_only_the_question(old, new, expected):
    assert expected in chat(new, turns(old))


def test_workspace_does_not_skip_unresolved_financial_correction(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from sqlalchemy.dialects import postgresql
    from app.services import workspace_dialogue as dialogue

    monkeypatch.setattr(dialogue, "workspace_dialogue_enabled", lambda: True)
    monkeypatch.setattr(dialogue, "live_staging_enabled", lambda: False)
    scope = SimpleNamespace(owner_id=1, thread_id="t", request_key="r", project_id="p", org_id="o",
                            brand_version=1, membership_version=1)
    results = Mock()
    results.all.return_value = [(Mock(), SimpleNamespace(kind="NEEDS_INPUT")), (Mock(), Mock())]
    db = SimpleNamespace(execute=AsyncMock(return_value=results))
    assert asyncio.run(dialogue.select_dialogue(db, scope)) == []
    query = db.execute.await_args.args[0].compile(dialect=postgresql.dialect())
    assert "observed_metrics_incomplete" in query.params.values()


@pytest.mark.parametrize("old,edit,repeat,final,expected", [
    (AOV, "Поправка: 15 заказов.", "Средний чек?", "Поправка: выручка 12000 ₽.", "12000/15 = 800 ₽"),
    (AOV, "Поправка: 15 заказов.", "Средний чек?", "Средний чек?", "30000/15 = 2000 ₽"),
    ("CAC: расходы на привлечение 5000 ₽, 10 новых клиентов.", "Поправка: 20 новых клиентов.",
     "А CAC?", "Уточняю. Расходы на привлечение 7000 ₽.", "7000/20 = 350 ₽"),
    ("30 заявок при расходах 6000 ₽.", "Исправление: 40 заявок.", "CPL?", "CPL?", "6000/40 = 150 ₽"),
])
def test_repeat_after_correction_keeps_corrected_totals(old, edit, repeat, final, expected):
    assert "=" in chat(edit, turns(old))
    assert "=" in chat(repeat, turns(old, edit))
    assert expected in chat(final, turns(old, edit, repeat))


def test_standalone_pair_then_full_replacement():
    old = "30000 ₽ выручки, 20 заказов."
    edit = "Поправка: выручка 12000 ₽, 15 заказов."
    assert "12000/15 = 800 ₽" in LeadFunnelCalculator().calculate_message(edit, previous=old).rows[0][1]
    assert "12000/15 = 800 ₽" in chat("Средний чек?", turns(old, edit))


@pytest.mark.parametrize("old,edit", [
    ("30000 ₽ выручки, 20 заказов.", "Поправка: 15 заказов, 10 заказов."),
    (RATE, "Поправка: 110 заявок и 10 продаж. Нет, заявок было 150."),
    (RATE, "Уточняю. Конверсия: 10 продаж из 110 заявок. На самом деле 150."),
    (RATE, "Уточняю. Конверсия: 100 заявок и 10 продаж. Заявок было 200."),
    ("Посчитай стоимость заявки: расход 1000 ₽, 5 заявок.", "Уточняю. 1000 ₽, 4 заявки."),
])
def test_unresolved_amendments_are_observations_needed(old, edit):
    with pytest.raises(ObservationsNeeded):
        LeadFunnelCalculator().calculate_message(edit, previous=old)
    assert "=" not in chat(edit, turns(old))


def test_partial_edit_after_rejected_cohort_never_returns_to_generation():
    history = turns(RATE, "Поправка: 80 заявок другой когорты.")
    assert "=" not in chat("Поправка: 8 продаж.", history)
    assert "=" not in chat("Поправка: 8 продаж.", ())


@pytest.mark.parametrize("suffix", ["Продаж не было.", "На самом деле продаж нет.", "Продажи отменены."])
def test_verbal_retraction_does_not_need_a_second_number(suffix):
    edit = "Поправка: Конверсия 100 заявок и 12 продаж. " + suffix
    with pytest.raises(ObservationsNeeded):
        LeadFunnelCalculator().calculate_message(edit, previous=RATE)
    assert "=" not in chat(edit, turns(RATE))


@pytest.mark.parametrize("retraction", [
    "Продаж не было.", "На самом деле продаж нет.", "Не было заявок.", "Все продажи отменены.",
])
def test_retraction_without_marker_invalidates_inline_and_prior_counts(retraction):
    from app.marketing_tools.observed_metrics import observed_metrics

    for text, history in ((RATE + " " + retraction, []), (retraction, turns(RATE))):
        assert "=" not in chat(text, history)
    with pytest.raises(ObservationsNeeded):
        observed_metrics(RATE + " " + retraction)
    assert "=" not in chat("Конверсия?", turns(RATE, retraction))


def test_unrelated_absence_is_not_a_stage_retraction():
    assert "12/100 × 100 = 12%" in chat(RATE + " Про конкурентов данных нет.")
    assert _local_calculation("Напиши пост о том, что заявок нет.", turns(RATE)) is None
