from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

from pydantic import BaseModel, Field

from app.channel_preferences import owner_channel_update
from app.config import settings
from app.llm.openai_text import chat as openai_chat
from app.prompts.assistant_prompts import FACTS_EXTRACT_SYSTEM_PROMPT
from app.agents.utils import safe_json_parse
import json
import re


class FactsPayload(BaseModel):
    # делаем не обязательным + безопасный дефолт
    facts: Dict[str, Any] = Field(default_factory=dict)
    conflicts: list[str] = Field(default_factory=list)


FACTS_TEMPLATE: Dict[str, Any] = {
    "brand_name": None,
    "product_description": None,
    "offer": None,
    "audience": None,
    "geo": None,
    "language": None,
    "goals": None,
    "tone": None,
    "channels": [],
    "pricing": None,
    "constraints": None,
    "competitors": None,
    "instagram_intake": None
}


def _coerce_conflicts(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(x) for x in value if str(x).strip()]
    # если модель вернула dict (как в твоей ошибке) — считаем что конфликтов нет
    if isinstance(value, dict):
        return []
    return [str(value)]


def _extract_top_level_facts(data: Dict[str, Any]) -> Dict[str, Any]:
    """
    Если LLM вернула факты НЕ внутри поля facts, а на верхнем уровне —
    аккуратно собираем только ключи из FACTS_TEMPLATE.
    """
    out: Dict[str, Any] = {}
    for k in FACTS_TEMPLATE.keys():
        if k in data:
            out[k] = data.get(k)
    return out


def _normalize_llm_payload(raw: Any) -> Tuple[Dict[str, Any], list[str]]:
    """
    Приводим ответ модели к виду:
    {
      "facts": {...},
      "conflicts": [...]
    }
    """
    if not isinstance(raw, dict):
        return {}, []

    # 1) conflicts
    conflicts = _coerce_conflicts(raw.get("conflicts"))

    # 2) facts
    facts = raw.get("facts")
    if isinstance(facts, dict):
        facts_dict = facts
    else:
        # если facts нет или он не dict — пробуем собрать с верхнего уровня
        facts_dict = _extract_top_level_facts(raw)

    # 3) отфильтруем только разрешённые ключи
    facts_dict = {k: v for k, v in facts_dict.items() if k in FACTS_TEMPLATE
                  and v not in (None, [], {}) and (not isinstance(v, str) or v.strip())}

    return facts_dict, conflicts


def owner_statements(text):
    text = re.sub(r'\b(бренд|продукт|название)\s*[:—-]?\s*[«“"]([^»”"\n.!?]+)[»”"]',
                  r"\1 \2", text.casefold())
    text = re.sub(r'«[^»]*»|“[^”]*”|"[^"]*"', " ", text)
    return "\n".join(
        clause for clause in re.split(r"(?<=[.!?;])\s+|\n+", text)
        if "?" not in clause and not re.search(
            r"\b(?:например|пример|цитата|допустим|представим|предположим|если|"
            r"у конкурент(?:а|ов)|их (?:аудитория|бренд|продукт|канал|бюджет)|гипотеза|for example|suppose|what if|imagine)\b", clause)
    )


def _grounded(items, source):
    return all(isinstance(item, (str, int, float)) and str(item).strip()
               and re.search(r"(?<!\w)" + re.escape(str(item).strip().casefold()) + r"(?!\w)", source)
               for item in items)


async def extract_facts(
    current_facts: Optional[Dict[str, Any]],
    last_user_message: str,
    url_summaries: list[dict] | None = None,
    url_insights: dict | None = None,
    profile_channels=None,
) -> Dict[str, Any]:
    compact_url_summaries = []
    for s in (url_summaries or [])[:3]:
        if not isinstance(s, dict):
            continue
        compact_url_summaries.append(
            {
                "url": s.get("final_url") or s.get("url"),
                "page_type": s.get("page_type"),
                "ok": bool(s.get("ok")),
                "status_code": s.get("status_code"),
                "title": s.get("title"),
                "meta_description": s.get("meta_description"),
                "h1": s.get("h1"),
                "cta_texts": s.get("cta_texts"),
                "warnings": s.get("warnings") or [],
            }
        )

    payload = {
        "current_facts": current_facts or FACTS_TEMPLATE,
        "last_user_message": last_user_message,
        "schema": FACTS_TEMPLATE,
        "url_context": {
            "url_insights": url_insights,  # <-- главное
            "url_summaries": compact_url_summaries  # <-- fallback
        },
    }

    messages = [
        {"role": "system", "content": FACTS_EXTRACT_SYSTEM_PROMPT},
        {"role": "user", "content": "INPUT_JSON:\n" + json.dumps(payload, ensure_ascii=False)},
    ]

    content, _usage = await openai_chat(
        messages=messages,
        model=settings.DEFAULT_TEXT_MODEL_LIGHT,
        response_format={"type": "json_object"},
        task="facts_json",
    )

    data = safe_json_parse(content)

    facts_dict, conflicts = _normalize_llm_payload(data)
    validated = FactsPayload(facts=facts_dict, conflicts=conflicts)

    # Мерж: дефолты + текущие факты + новые факты
    base = dict(FACTS_TEMPLATE)
    base.update(current_facts or {})
    # A model suggestion must be grounded in this turn. Never take new
    # values from an example, a question, or the assistant's prior reply.
    statements = owner_statements(last_user_message)
    previous = base.get("channels") or []
    if not previous and not base.get("channels_withdrawn"):
        previous = profile_channels or []
    previous = previous if isinstance(previous, (list, tuple)) else [previous]
    channels = owner_channel_update([name for name in previous if isinstance(name, str)], last_user_message,
                                    withdrawn=base.get("channels_withdrawn"))
    external = "\n".join(str(s[field]) for s in compact_url_summaries if s["ok"]
                         for field in ("title", "h1", "meta_description", "cta_texts") if s[field]).casefold()
    if url_insights and url_insights.get("manual_instagram_insights"):
        external += "\n" + json.dumps(url_insights["manual_instagram_insights"], ensure_ascii=False).casefold()
    # Withdrawals are explicit owner actions. A missing model field is
    # never sufficient. Keep the mask local to this conversation.
    stored = base.get("withdrawn_fields")
    withdrawn = {key for key in ("audience", "pricing", "offer") if isinstance(stored, list) and key in stored}
    cancellation = re.search(
        r"\b(?:отменяю|отменяем|забудь(?:те)?|убери(?:те)?) "
        r"(?:(?:ранее|указанную|прежнюю|целевую|нашу) )*аудиторию\b", statements,
    )
    if cancellation:
        withdrawn.add("audience")
        base["audience"] = None
    product = validated.facts.get("product_description")
    if (isinstance(product, str) and _grounded([product], statements)
            and product.casefold() != str(base.get("product_description")).casefold()
            and (base.get("product_description") or re.search(r"\b(?:меняем продукт|теперь продукт|новый продукт)\b", statements))):
        for dependent in ("pricing", "offer"):
            base[dependent] = None
            withdrawn.add(dependent)
    for key, value in validated.facts.items():
        if key == "channels":
            # Mentions in a model delta or a website are never permission.
            continue
        items = value if isinstance(value, list) else [value]
        source = statements
        if key == "audience" and cancellation:
            # Words inside the withdrawal name the old audience, not a new one.
            source = "\n".join(statements[cancellation.end():].splitlines()[1:])
        if _grounded(items, source):
            if key == "audience" and re.fullmatch(r"неизвестн\w*|не указан\w*", str(value), re.I):
                continue
            base[key] = value
            withdrawn.discard(key)
        elif external and key not in withdrawn and not base.get(key) and _grounded(items, external):
            # External enrichment may fill gaps but cannot revise owner facts.
            base[key] = value

    if withdrawn:
        base["withdrawn_fields"] = sorted(withdrawn)
    else:
        base.pop("withdrawn_fields", None)

    # Нормализация channels (чтобы не было None/строки)
    if channels is not None:
        if channels:
            base.pop("channels_withdrawn", None)
        else:
            base["channels_withdrawn"] = True
    ch = channels if channels is not None else base.get("channels")
    if base.get("channels_withdrawn"):
        ch = []
    if ch is None:
        base["channels"] = []
    elif isinstance(ch, str):
        base["channels"] = [x.strip() for x in ch.split(",") if x.strip()]
    elif isinstance(ch, list):
        base["channels"] = [str(x).strip() for x in ch if str(x).strip()]
    else:
        base["channels"] = [str(ch).strip()] if str(ch).strip() else []

    return {"facts": base, "conflicts": validated.conflicts}
