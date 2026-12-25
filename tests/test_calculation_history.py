"""Archive projections must use native Telegram formula and assumption labels."""
from decimal import Decimal

import pytest

from app.marketing_copilot.api_contracts import DirectResponse
from app.marketing_copilot.presentation import calculation_presentation
from app.marketing_tools.lead_funnel import FunnelInput, FunnelTarget, LeadFunnelCalculator
from app.services.web_telegram_archive import copilot_sections
from bot import copilot_contracts, copilot_rendering


@pytest.mark.parametrize("target,values,expected", [
    (FunnelTarget.LEADS, dict(budget=10000, cpl=500), "Лиды — 20"),
    (FunnelTarget.LEADS, dict(budget=10000, cpc=50, conversion_rate_percent=2), "Клики — 200"),
    (FunnelTarget.LEADS, dict(traffic=0, conversion_rate_percent=2), "Лиды — 0.00"),
    (FunnelTarget.LEADS, dict(budget=1, cpl=10000000), "Лиды — 0.0000001"),
    (FunnelTarget.REQUIRED_TRAFFIC, dict(required_leads=6, conversion_rate_percent=5), "Необходимый трафик — 120"),
    (FunnelTarget.REQUIRED_BUDGET, dict(required_leads=6, cpl=500), "Необходимый бюджет — 3000"),
])
def test_localized_saved_funnel_preserves_numbers_and_custom_text(target, values, expected):
    inputs = FunnelInput(target=target, **{k: Decimal(v) for k, v in values.items()})
    result = LeadFunnelCalculator().execute(inputs)
    calculation = calculation_presentation(result)
    custom = "Примечание автора про CPL и бюджет."
    calculation.assumptions.append(custom)
    stored = DirectResponse(calculation=calculation)
    wire = stored.model_dump_json()
    native = copilot_contracts.DirectResponse.model_validate_json(wire)
    pages = "\n".join(copilot_rendering.calculation(native.calculation))
    (heading, text), = copilot_sections(stored)
    assert heading == "Расчёт" and expected in text.splitlines()
    assert text.splitlines()[0] in pages
    if result.formula == "required_leads/rate":
        assert "(конверсия в процентах / 100)" in text
    if expected == "Лиды — 0.0000001":
        assert "Лиды: 0.0000001" in pages.splitlines()
    assert result.formula not in text
    for original in result.assumptions:
        assert original not in text
    for fragment in ("Все суммы в одной валюте", "Стоимость и конверсия", custom):
        assert fragment in text and fragment in pages
    assert copilot_sections(stored) == [(heading, text)]
    assert stored.model_dump_json() == wire
