"""Select bounded accepted turns for one authorized Workspace execution."""
import json
import re
from urllib.parse import urlsplit

from sqlalchemy import and_, func, or_, select

from app.config import settings
from app.llm.staging_policy import live_staging_enabled
from app.models import WorkspaceMessage, WorkspaceResultSnapshot
from app.services.brand_context_scope import excludes_saved_brand
from app.services.requested_reply_format import RequestedReplyFormat
from app.services.workspace_execution import has_synthetic_record


MAX_TURNS = 4
MAX_CONTEXT_BYTES = 10000
_CHAT_KINDS = ("CHAT_REPLY", "DIRECT_RESULT", "MODULE_RESULT", "RUN")
_REFERENCES = re.compile(
    r"предыдущ\w*\s+(?:ответ\w*|текст\w*|результат\w*|стратег\w*)|"
    r"\b(?:первый|второй|третий|четв[её]ртый|последний)\s+пункт\b|"
    r"^\s*(?:продолжай|продолжи|сократи|перепиши|распиши подробнее)\b|"
    r"\b(?:это|этот ответ)\s+(?:в виде|таблиц\w*|к моему бренду)|"
    r"\b(?:а какие ещё варианты|previous answer|previous result|prior strategy|second point)\b",
    re.IGNORECASE,
)
_STRATEGY_EDIT = re.compile(
    r"\b(?:адаптируй|обнови|измени|переделай|скорректируй|пересмотри)\w*\s+"
    r"(?:эту\s+|прошлую\s+|предыдущую\s+|существующую\s+)?стратеги\w*|"
    r"\b(?:revise|adjust|adapt|update)\s+(?:the|this|previous|prior)\s+strategy\b",
    re.IGNORECASE,
)
_PRIVATE_TEXT = re.compile(
    r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b|"
    r"\b(?:sk-[A-Z0-9_-]{12,}|[0-9]{6,}:[A-Z0-9_-]{20,}|"
    r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}|[0-9a-f]{32,64})\b|"
    r"\b(?:bearer\s+[^\s,;]+|(?:password|session_token|cookie|api_key|telegram_id)\s*[:=]\s*[^\s,;]+)",
    re.IGNORECASE,
)
_DOCUMENT_EDIT_INSTRUCTIONS = frozenset({
    "Сократи текст, сохрани основные мысли и факты.",
    "Расширь текст, сохрани его цель, факты и форматирование.",
    "Переформулируй текст ясно и естественно, сохрани смысл и форматирование.",
    "Перепиши текст в деловом и понятном стиле, сохрани факты и Markdown.",
    "Адаптируй текст под целевую аудиторию, указанную в контексте этого бренда.",
})
_DOCUMENT_EDIT_BOUNDARY = (
    " Верни только готовый к вставке текст в Markdown, без комментариев и без обрамления блоком кода."
    "\n\nТекст для редактирования\n\n"
)


def synthetic_dialogue_enabled():
    """Offline fixtures are valid only on the dedicated local stack."""
    database = urlsplit(settings.DATABASE_URL).path.removeprefix("/")
    return (
        settings.WEB_WORKSPACE_SYNTHETIC_CONVERSATION_ENABLED
        and database.startswith("smm_mvp_test_w2_")
        and settings.OPENAI_BASE_URL == "http://127.0.0.1:8090/v1"
        and settings.OPENAI_API_KEY == "w2-synthetic-offline"
    )


def workspace_dialogue_enabled():
    if settings.WEB_WORKSPACE_AUTHENTICATED_DIALOGUE_ENABLED:
        return settings.authenticated_dialogue_enabled()
    return synthetic_dialogue_enabled() or live_staging_enabled()


def redact_provider_text(value):
    return _PRIVATE_TEXT.sub("[скрыто]", value)


def document_edit_parts(message):
    instruction, separator, source = message.partition(_DOCUMENT_EDIT_BOUNDARY)
    if separator and instruction in _DOCUMENT_EDIT_INSTRUCTIONS:
        return instruction, source


def is_document_edit_request(message):
    """Recognize the current Documents editor's self-contained Workspace handoff."""
    parts = document_edit_parts(message)
    return bool(parts and parts[1].strip())


def references_dialogue(message, *, has_strategy):
    return bool(_REFERENCES.search(message) or RequestedReplyFormat.chooses_from_prior_options(message)
                or (has_strategy and _STRATEGY_EDIT.search(message)))


def dialogue_reply_format(message):
    normalized = re.sub(r"\bтр[её]х\s+предложен", "три предложен", message, flags=re.IGNORECASE)
    normalized = re.sub(r"\b(?:в виде|как)\s+таблиц\w*", "только таблицей", normalized, flags=re.IGNORECASE)
    normalized = re.sub(r"\bэто\s+таблицей\b", "это только таблицей", normalized, flags=re.IGNORECASE)
    return RequestedReplyFormat.from_text(normalized)


_PRIOR_DELIVERABLE = re.compile(
    r"^\s*(?:пожалуйста,?\s+)?(?:составь|подготовь|сделай|дай|напиши|предложи)(?:те)?\s+"
    r"[^.!?;\n]{0,80}\b(?:календарь|контент[ -]?план|пост\w*|объявлени\w*|текст\w*|"
    r"публикаци\w*|приглашени\w*|анонс\w*|сообщени\w*)\b", re.I)
_SUBJECT = re.compile(r"^\s*(?:(уточняю|уточнение|поправка)\s*[:,—-]\s*)?([а-яё]{4,})\b", re.I)
_QUANTITY = re.compile(
    r"\b\d+(?:[,.]\d+)?\s*(?:[₽€$]|(?:руб\w*|евро|доллар\w*|кг|г|л|мл|литр\w*|грамм\w*|"
    r"час\w*|мест\w*|окна|окон|штук\w*|дней|недел\w*)\b)", re.I)
_NEW_TASK = re.compile(
    r"\?|://|\b(?:сделай|дай|подготовь|перепиши|составь|покажи|напиши|предложи|посчитай|рассчитай|"
    r"объясни|сравни|разработай|построй|проанализируй|отмени|отменяй|забудь|останови|оставь)(?:те)?\b|"
    r"\b(?:новая задача|другой проект|стратеги\w*|отмена|стоп|без (?:изменений|правок)|"
    r"не\s+(?:нуж\w*|надо|стоит|меня\w*|трога\w*|прав\w*|обновля\w*|переделыва\w*|переписыва\w*))\b", re.I)


def factual_update_format(message, previous):
    """Only carry an accepted bounded task across a same-subject factual amendment."""
    if (previous.get("kind") != "CHAT_REPLY" or excludes_saved_brand(message) or _NEW_TASK.search(message)
            or dialogue_reply_format(message) or not _PRIOR_DELIVERABLE.search(previous["user"])):
        return None
    subject = _SUBJECT.match(message)
    if not subject or len(_QUANTITY.findall(message)) < (1 if subject[1] else 2):
        return None
    # Allow a Russian noun's case ending to differ between the two user turns.
    # Never infer the subject from generated content or profile data.
    stem = re.sub("[аяыиеоу]$", "", subject[2].casefold())
    if not re.search(rf"\b{stem}(?:а|у|е|ом|ы|и|ой|я|ю|ов)?\b", previous["user"], re.I):
        return None
    shape = dialogue_reply_format(previous["user"])
    return shape if shape and shape.accepts(previous["assistant"]) else None


def _excerpt(text, maximum):
    return redact_provider_text(text).encode("utf-8")[:maximum].decode("utf-8", errors="ignore")


def _accepted_text(snapshot):
    from app.services.workspace_results import canonical_hash, decode_snapshot

    if canonical_hash(snapshot.payload) != snapshot.payload_hash:
        return ""
    decoded = decode_snapshot(snapshot)
    if snapshot.kind == "CHAT_REPLY":
        return decoded.reply
    if snapshot.kind == "DIRECT_RESULT":
        value = decoded.calculation.model_dump(mode="json", exclude_none=True)
    elif snapshot.kind == "MODULE_RESULT":
        value = decoded.result.model_dump(mode="json", exclude_none=True)
    elif decoded.strategy is not None:
        value = decoded.strategy.model_dump(mode="json", exclude_none=True)
    else:
        value = {"details": [detail.model_dump(mode="json", exclude_none=True) for detail in decoded.details]}
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


_BUSINESS_FIELD = re.compile(
    r"(?:продукт|география|регион|аудитория|целевая аудитория|язык|стиль|каналы|тон|"
    r"product|geography|audience|language|tone|channels)\s*[:—-]\s*[\w -]+[.!;]?", re.I,
)


def _business_excerpt(text):
    # Across an incomplete calculation never carry operands, prior answers,
    # free-form instructions or fragments of a truncated field.
    return "\n".join(part for part in re.split(r"(?<=[.!;])\s+|\n+", text)
                     if _BUSINESS_FIELD.fullmatch(part) and not excludes_saved_brand(part)
                     and not re.search(r"\d|\b(?:бюджет\w*|выручк\w*|прибыл\w*|затрат\w*|цен[ауы]|"
                                       r"расход\w*|руб\w*|заяв\w*|продаж\w*|если|например|допустим|"
                                       r"budget|revenue|profit|sales|cost|example|if)\b", part, re.I))


async def select_dialogue(db, scope, *, telegram_grant=None, restoring=False):
    """Freeze excerpts and immutable references while holding the thread lock."""
    from app.web_security import WebFailure

    if not workspace_dialogue_enabled():
        return []
    source = WorkspaceMessage.generation_context["scope"]
    native = and_(source["delegation"].astext.is_(None), source["telegram_history_grant"].astext.is_(None))
    authors = and_(WorkspaceMessage.author_id == scope.owner_id, native)
    if telegram_grant is not None:
        binding = getattr(telegram_grant, "origin_binding_id", None)

        def same_grant(value):
            return and_(value["grant_version"].astext == str(telegram_grant.grant_version),
                        value["origin_binding_id"].astext == (str(binding) if binding else None))

        authors = or_(
            and_(WorkspaceMessage.author_id == telegram_grant.resource_owner_id,
                 or_(native, same_grant(source["telegram_history_grant"]))),
            and_(WorkspaceMessage.author_id == telegram_grant.author_id, same_grant(source["delegation"])),
        )
    query = select(WorkspaceMessage, WorkspaceResultSnapshot).join(
        WorkspaceResultSnapshot, WorkspaceResultSnapshot.request_id == WorkspaceMessage.id,
    ).where(
        WorkspaceMessage.thread_id == scope.thread_id,
        authors,
        WorkspaceMessage.request_key != scope.request_key,
        source["project_id"].astext == str(scope.project_id),
        source["org_id"].astext == str(scope.org_id),
        source["brand_version"].astext == str(scope.brand_version),
        source["membership_version"].astext == str(scope.membership_version),
        or_(
            and_(WorkspaceResultSnapshot.kind.in_(_CHAT_KINDS),
                 WorkspaceResultSnapshot.state.in_(("completed", "completed_with_limitations"))),
            and_(WorkspaceResultSnapshot.kind == "NEEDS_INPUT",
                 WorkspaceResultSnapshot.state == "needs_input",
                 WorkspaceResultSnapshot.payload["code"].astext == "observed_metrics_incomplete"),
        ),
    ).order_by(WorkspaceResultSnapshot.seq.desc()).limit(MAX_TURNS)
    if settings.authenticated_dialogue_enabled():
        if restoring:
            # Clarification revisions may follow other completed messages. Freeze
            # the original cutoff even when a later revision itself is resumed.
            cutoff = select(func.min(WorkspaceMessage.seq)).where(
                WorkspaceMessage.thread_id == scope.thread_id,
                WorkspaceMessage.author_id == scope.owner_id,
                WorkspaceMessage.request_key == scope.request_key,
            ).correlate(None).scalar_subquery()
            query = query.where(WorkspaceResultSnapshot.seq < cutoff)
        # Never opt legacy or QA data into provider history on a mode switch.
        query = query.where(WorkspaceMessage.generation_context["authenticated_v1"].astext.is_not(None))
    else:
        query = query.where(WorkspaceMessage.generation_context["authenticated_v1"].astext.is_(None))
    dialogue = []
    financial_barrier = False
    for request, snapshot in (await db.execute(query)).all():
        if live_staging_enabled() and not has_synthetic_record(request):
            continue
        # A partial correction can invalidate the last completed result.
        # Do not expose an unaccepted answer or replay facts from before it.
        if snapshot.kind == "NEEDS_INPUT":
            financial_barrier = True
            continue
        if financial_barrier and snapshot.kind != "CHAT_REPLY":
            continue
        user_text = request.input_json["message"]
        if is_document_edit_request(user_text):
            continue  # An editor selection is not context for subsequent prompts.
        if financial_barrier:
            user_text = _business_excerpt(user_text) if not excludes_saved_brand(user_text) else ""
            if not user_text or len(user_text.encode("utf-8")) > 600:
                continue
        try:
            answer = _accepted_text(snapshot)
        except WebFailure:
            continue
        if not answer:
            continue
        used_scope = request.generation_context["scope"]
        candidate = {
            "request_id": str(request.id), "snapshot_id": str(snapshot.id),
            "kind": snapshot.kind, "user": _excerpt(user_text, 600),
            **({"linked_history": True} if "delegation" in used_scope or "telegram_history_grant" in used_scope else {}),
            "assistant": "" if financial_barrier else _excerpt(answer, 4400 if snapshot.kind == "RUN" else 1400),
        }
        selected = [candidate, *dialogue]
        if len(json.dumps(provider_history(selected), ensure_ascii=False).encode("utf-8")) <= MAX_CONTEXT_BYTES:
            dialogue = selected
    if telegram_grant is not None and not financial_barrier and len(dialogue) < MAX_TURNS:
        from app.services.workspace_telegram_origins import dialogue_prefix

        older_turns = await dialogue_prefix(db, telegram_grant)
        for turn in reversed(older_turns[-(MAX_TURNS - len(dialogue)):]):
            selected = [turn, *dialogue]
            if len(json.dumps(provider_history(selected), ensure_ascii=False).encode("utf-8")) <= MAX_CONTEXT_BYTES:
                dialogue = selected
    return dialogue


def freeze_dialogue(dialogue):
    """Normal mode persists a commitment only, never additional copies of earlier turns."""
    from app.llm.staging_policy import payload_digest

    if settings.authenticated_dialogue_enabled():
        return {"authenticated_v1": payload_digest(dialogue)}
    return {"dialogue": dialogue} if dialogue else {}


async def restore_dialogue(db, scope, saved):
    from app.llm.staging_policy import payload_digest
    from app.services.workspace_execution import WorkspaceAccessChanged

    if settings.authenticated_dialogue_enabled() != ("authenticated_v1" in saved):
        raise WorkspaceAccessChanged()
    if "authenticated_v1" not in saved:
        return saved.get("dialogue", [])
    if saved["authenticated_v1"] == payload_digest([]):
        return []
    grant = getattr(scope, "delegation", None) or getattr(scope, "telegram_history_grant", None)
    dialogue = await select_dialogue(db, scope, telegram_grant=grant, restoring=True)
    if saved["authenticated_v1"] != payload_digest(dialogue):
        raise WorkspaceAccessChanged()
    return dialogue


def provider_history(dialogue):
    """Provenance IDs, scope, keys and timestamps stay on the server."""
    return [
        message
        for turn in dialogue
        for message in (
            {"role": "user", "text": turn["user"]},
            {"role": "assistant", "text": turn["assistant"]},
        )
    ]
