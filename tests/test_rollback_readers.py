"""The rollback build can replay 1.0.1 results but never start a new market task."""
import asyncio
import copy
import json

import pytest

from app.marketing_copilot.application_contracts import CopilotRequest, ResultKind
from app.marketing_copilot.contracts import CopilotContractError, IntentKind, MarketingIntent
from app.marketing_copilot.execution_store import ExecutionStore, RESPONSE
from app.marketing_copilot.interpretation_store import validate_interpretation
from app.services.web_telegram_archive import copilot_sections
from bot import copilot_contracts, copilot_rendering
from tests.test_copilot_application import service
from tests.test_marketing_copilot import intent


def test_replay_observed_receipt_with_reordered_json_keys():
    raw = {"schema_version": "copilot_api.v1", "owned_site": None, "kind": "DIRECT_RESULT",
           "calculation": {"calculation_type": "observed_metrics", "table": False, "inputs": {},
                           "formula": "целевые действия / исходное число × 100%", "assumptions": [],
                           "outputs": {"Итого": "10/100 × 100 = 10%", "Этап": "50/100 × 100 = 50%"},
                           "row_order": ["Этап", "Итого"]}}
    saved = RESPONSE.validate_python(raw)
    assert ExecutionStore.decode_workspace_response(raw) == saved
    archive = copilot_sections(saved)[0][1]
    assert archive.index("50%") < archive.index("10%")
    response = copilot_contracts.DirectResponse.model_validate_json(saved.model_dump_json())
    assert copilot_rendering.calculation(response.calculation) == [
        "Этап: 50/100 × 100 = 50%\nИтого: 10/100 × 100 = 10%"]


@pytest.mark.parametrize("message", ["Проведи анализ рынка книг.", "Что такое рынок? Ответь одним предложением."])
def test_new_market_intent_is_read_only_and_non_executing(message):
    raw = {"intent": {**intent().model_dump(mode="json"), "kind": "MARKET_ANALYSIS"}, "projection": {"facts": []}}
    original = copy.deepcopy(raw)
    interpreted = validate_interpretation(raw, message)
    assert raw == original
    assert interpreted.intent.kind is IntentKind.UNSUPPORTED
    assert "MARKET_ANALYSIS" not in json.dumps(MarketingIntent.model_json_schema())
    svc = service(IntentKind.CONVERSATION)
    result = asyncio.run(svc.execute(CopilotRequest(actor_id=1, request_id="saved", message=message),
                                     interpreted=interpreted))
    assert result.kind is ResultKind.NEEDS_INPUT
    assert not result.conversation_delegate and result.module_result is None and result.workflow is None
    svc.interpreter._model_call.assert_not_awaited()


def test_compatibility_does_not_allow_bad_data_or_arbitrary_future_intents():
    raw = {"intent": {**intent().model_dump(mode="json"), "kind": "MARKET_ANALYSIS"}, "projection": {"facts": []}}
    for invalid in ({"external_evidence_required": "false"}, {"provided_urls": ["https://unrelated.example"]},
                    {"kind": "UNKNOWN_NEW_HANDLER"}):
        with pytest.raises(CopilotContractError):
            validate_interpretation({**raw, "intent": {**raw["intent"], **invalid}}, "Проведи анализ рынка книг.")
