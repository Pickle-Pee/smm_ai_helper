from __future__ import annotations

import logging
from typing import Any, Dict, List

from pydantic import ValidationError

from app.config import settings
from app.llm.spend_journal import stage
from app.llm.provider_admission import ProviderDispatchPaused
from app.llm.staging_policy import StagingBudgetExhausted, StagingProviderDenied
from app.marketing_tools.financial_metrics import QUESTIONS, asks_for_observations
from app.marketing_tools.lead_funnel import LeadFunnelCalculator, ToolInputNeeded
from app.marketing_tools.observation_revisions import calculation_history, is_calculation_edit
from app.marketing_tools.observed_metrics import ObservationsNeeded, ObservedMetrics
from app.services.assistant_core import generate_assistant_reply
from app.services.assistant_normalizer import normalize_assistant_payload, normalize_payload_text, normalize_plain_text
from app.services.qc_shortener import qc_shorten
from app.services.requested_reply_format import RequestedReplyFormat
from app.services.response_policy import enforce_policy


def _local_calculation(text, messages):
    # Native chat includes the current user turn. Workspace passes prior turns only.
    history = messages[:-1] if messages and messages[-1] == {"role": "user", "text": text} else messages
    users = []
    for i in range(len(history) - 1, max(0, len(history) - 9), -2):
        if history[i].get("role") != "assistant" or history[i - 1].get("role") != "user":
            break
        users.append(history[i - 1].get("text"))
    previous = calculation_history(users[::-1])
    edit = is_calculation_edit(text, previous)
    if not (edit or asks_for_observations(text)):
        return None
    try:
        report = LeadFunnelCalculator().calculate_message(text, previous=previous)
    except ObservationsNeeded as exc:
        return QUESTIONS.get(exc.field, QUESTIONS["financial_scope"])
    except ToolInputNeeded:
        return QUESTIONS["financial_scope"] if edit else None
    if not isinstance(report, ObservedMetrics):
        return None
    if report.table:
        return "Показатель | Расчёт\n--- | ---\n" + "\n".join(f"{k} | {v}" for k, v in report.rows)
    return "\n".join(f"{k}: {v}" for k, v in report.rows)


class ChatResponseService:
    """Generates and normalizes assistant responses for chat flows."""

    def __init__(self, logger: logging.Logger | None = None) -> None:
        self.logger = logger or logging.getLogger(__name__)

    @staticmethod
    def normalize(payload: Dict[str, Any]) -> Dict[str, Any]:
        return normalize_assistant_payload(enforce_policy(normalize_payload_text(payload)))

    async def generate(
        self,
        user_message: str,
        summary: str,
        facts_json: Dict[str, Any],
        last_messages: List[Dict[str, str]],
        url_summaries: List[Dict[str, Any]] | None = None,
        *,
        workspace_dialogue: bool = False,
        continued_format: RequestedReplyFormat | None = None,
    ) -> Dict[str, Any]:
        if local_reply := _local_calculation(user_message, last_messages):
            return {"reply": local_reply, "actions": [], "follow_up_question": None}
        if workspace_dialogue:
            from app.services.workspace_dialogue import dialogue_reply_format

            reply_format = dialogue_reply_format(user_message) or continued_format
        else:
            reply_format = RequestedReplyFormat.from_text(user_message)
        assistant_raw = await generate_assistant_reply(
            user_message=user_message,
            summary=summary,
            facts_json=facts_json,
            last_messages=last_messages,
            url_summaries=url_summaries,
            **({"reply_format": reply_format} if reply_format is not None else {}),
            **({"workspace_dialogue": True} if workspace_dialogue else {}),
            **({"factual_update": True} if continued_format else {}),
        )
        if reply_format is not None:
            raw_reply = assistant_raw.get("reply")
            reply = normalize_plain_text(raw_reply).strip() if isinstance(raw_reply, str) else ""
            if not reply_format.accepts(reply):
                self.logger.info("Assistant result did not match the requested reply format")
                if workspace_dialogue:
                    return {"reply": "", "actions": [], "follow_up_question": None}
                reply = ("Requested format unavailable." if reply_format.language == "English" else
                         "Не удалось подготовить ответ в заданном формате. Попробуйте отправить запрос ещё раз.")
            elif workspace_dialogue and reply_format.table_only:
                reply = reply_format.markdown_table(reply)
            return {"reply": reply, "actions": [], "follow_up_question": None}
        if workspace_dialogue and settings.authenticated_dialogue_enabled():
            from app.web_workspace_dto import WebChatReply

            # QC receives only the two display fields. Model extras are neither
            # product data nor authorized input for a second provider call.
            try:
                draft = WebChatReply(reply=assistant_raw.get("reply"),
                                      follow_up_question=assistant_raw.get("follow_up_question"))
            except ValidationError:
                return {"reply": ""}
            assistant_raw = draft.model_dump(include={"reply", "follow_up_question"})
        if workspace_dialogue and not assistant_raw.get("reply"):
            return {"reply": ""}
        assistant_policy = enforce_policy(normalize_payload_text(assistant_raw))

        try:
            with stage("qc"):
                assistant_qc = await qc_shorten(assistant_policy)
        except (StagingBudgetExhausted, ProviderDispatchPaused):
            if workspace_dialogue and settings.authenticated_dialogue_enabled():
                raise
            # The draft returned, but staging QC was not admitted. Never publish it.
            if workspace_dialogue:
                return {"reply": "", "actions": [], "follow_up_question": None}
            raise
        except StagingProviderDenied:
            raise
        except Exception as exc:
            if workspace_dialogue and settings.authenticated_dialogue_enabled():
                raise
            self.logger.error("qc_shorten failed unexpectedly error_type=%s", type(exc).__name__)
            assistant_qc = assistant_policy

        return self.normalize(assistant_qc)
