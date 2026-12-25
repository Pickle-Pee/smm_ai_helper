"""Telegram continuation/presentation state. Backend owns execution and run status."""
import base64
import hashlib
import re
import secrets

from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.utils.keyboard import InlineKeyboardBuilder
from pydantic import ValidationError

from bot import copilot_contracts as dto, copilot_rendering as render
from bot.backend import ONBOARDING_REQUIRED, WEB_BRAND_ERRORS
from bot.copilot_client import CopilotClient, CopilotError, RUN_ID
from bot.rendering import send_text, split_text

client = CopilotClient()
URL = re.compile(r"https?://[^\s<>]+", re.IGNORECASE)


class CopilotStates(StatesGroup):
    pending = State()


def request_key(actor, chat, message):
    return f"tg:{actor}:{chat}:{message}"


def run_callback(run_id):
    if not RUN_ID.fullmatch(run_id):
        raise ValueError("Invalid run ID")
    return "cs:" + base64.urlsafe_b64encode(bytes.fromhex(run_id)).decode().rstrip("=")


def decode_run(value):
    if not re.fullmatch(r"cs:[A-Za-z0-9_-]{43}", value):
        raise ValueError("Invalid callback")
    run_id = base64.urlsafe_b64decode(value[3:] + "=").hex()
    if run_callback(run_id) != value:
        raise ValueError("Noncanonical callback")
    return run_id


def keyboard(buttons):
    kb = InlineKeyboardBuilder()
    for title, data in buttons:
        kb.button(text=title, callback_data=data)
    kb.adjust(1)
    return kb.as_markup()


def status_keyboard(run_id):
    return keyboard([("Проверить готовность", run_callback(run_id))])


def action(pending, name):
    return f"cp:{pending['token']}:{name}"


async def save(state, pending, *, renew=False):
    if renew:
        pending["revision"] += 1
    pending["token"] = hashlib.sha256(
        f"{pending['nonce']}:{pending['payload']['request_key']}:{pending['revision']}".encode()).hexdigest()[:16]
    await state.update_data(copilot_pending=pending)
    await state.set_state(CopilotStates.pending)


async def seen(state, event):
    data = await state.get_data()
    events = data.get("copilot_seen", [])
    if event in events:
        return True
    await state.update_data(copilot_seen=[*events[-63:], event])
    return False


def urls(message):
    values = URL.findall(message.text or "")
    values.extend(e.url for e in (getattr(message, "entities", None) or []) if e.type == "text_link" and e.url)
    return list(dict.fromkeys(u.rstrip(".,;!?)\"'") for u in values))


async def finish(state):
    await state.update_data(copilot_pending=None)
    await state.set_state(None)


async def prompt_urls(message, state, pending):
    pending["phase"] = "urls"
    await save(state, pending, renew=True)
    count = len(pending["payload"].get("competitor_urls", []))
    buttons = [("Мой сайт", action(pending, "own")), (f"Конкурент ({count}/3)", action(pending, "competitor")),
        ("Источник рынка", action(pending, "market")), ("Не использовать как источник", action(pending, "skip")),
        ("Отмена", action(pending, "cancel"))]
    await send_text(message, f"Как использовать ссылку? Конкуренты: {count}/3.\n{pending['urls'][0]}", reply_markup=keyboard(buttons))


async def prompt_fields(message, state, pending, *, grouped=False):
    pending["phase"] = "fields"
    await save(state, pending, renew=True)
    fields = pending["fields"]
    if grouped:
        text = "Чтобы продолжить, нужно уточнить:\n" + "\n".join(
            f"{i}. {render.FIELDS.get(key, 'Уточните задачу и необходимые исходные данные.')}" for i, key in enumerate(fields, 1))
        text += "\n\nОтветьте по порядку, по одному сообщению."
    else:
        text = render.FIELDS.get(fields[0], "Уточните задачу и необходимые исходные данные.")
    await send_text(message, text, reply_markup=keyboard([("Отмена", action(pending, "cancel"))]))


CONFIRMATION_LIMIT = 3500  # UTF-16 units, matching send_text's single-message limit.
CONFIRMATION_CANDIDATE_LIMIT = 8


def confirmation_keyboard(pending):
    return keyboard([("Всё актуально", action(pending, "confirm")),
        ("Исправить сведения", action(pending, "manual")), ("Отмена", action(pending, "cancel"))])


def confirmation_block(owned):
    """Render whole observations only; never confirm an omitted or shortened claim."""
    heading = "Нашёл сведения о вашем бизнесе:"
    footer = "Если всё актуально, подтвердите данные. Если что-то изменилось — введите сведения вручную."
    omitted = "Показана часть сведений сайта. Подтверждение относится только к пунктам выше."
    units = lambda text: len(text.encode("utf-16-le")) // 2
    displayed, lines = [], []
    # Reserve the omission notice even when all candidates happen to fit.
    budget = CONFIRMATION_LIMIT - units(heading + "\n\n" + omitted + "\n\n" + footer)
    for candidate in owned.candidates:
        line = "\n• " + " ".join(candidate.statement.split())
        if not candidate.statement.strip() or len(displayed) >= CONFIRMATION_CANDIDATE_LIMIT:
            continue
        if units(line) > budget:
            continue
        displayed.append(candidate.statement_id)
        lines.append(line)
        budget -= units(line)
    text = heading + "".join(lines)
    if len(displayed) < len(owned.candidates):
        text += "\n\n" + omitted
    text += "\n\n" + footer
    sources = {candidate.source_url for candidate in owned.candidates if candidate.statement_id in displayed}
    if len(sources) == 1:
        source = "\n\nИсточник: " + next(iter(sources))
        if units(text + source) <= CONFIRMATION_LIMIT:
            text += source
    return text, displayed


async def prompt_confirmation(message, state, pending, owned):
    text, displayed = confirmation_block(owned)
    if not owned.snapshot_id or not displayed:
        pending["payload"].pop("confirmation", None)
        pending["fields"] = ["product_truth"]
        await prompt_fields(message, state, pending)
        return
    pending.update(owned=owned.model_dump(mode="json"), displayed_statement_ids=displayed, phase="confirmation")
    await save(state, pending, renew=True)
    await send_text(message, text, reply_markup=confirmation_keyboard(pending))


ERRORS = {
    **WEB_BRAND_ERRORS,
    "onboarding_required": ONBOARDING_REQUIRED,
    "presentation": "Не удалось обновить сообщение. Запрос ещё не отправлен. Повторите действие.",
    "unavailable": "Не удалось получить подтверждение сервера. Запрос мог быть принят. Кнопка «Повторить» восстановит сохранённый ответ с тем же ключом, если выполнение завершено. Статус стратегий доступен в /copilot_runs. Если исход неизвестен, повторная генерация автоматически не запускается.",
    "auth": "Не удалось подключиться к сервису: требуется проверка настройки доступа. Сообщите администратору.",
    "not_found": "Результат не найден.",
    "invalid_state": "Не удалось принять данные запроса. Начните новый запрос: /new",
    "temporary": "Сервис временно недоступен. Можно повторить запрос чуть позже.",
    "server": "Ошибка сервиса. Попробуйте позже.",
    "execution_invalid": "Не удалось получить корректный результат выполнения. Начните новый запрос или сообщите администратору.",
    "invalid_response": "Не удалось прочитать ответ сервиса. Попробуйте позже.",
    "stale_context": "Контекст изменился. Откройте текущее меню и начните новый запрос.",
    "request_conflict": "Этот запрос уже был запущен с другим контекстом. Начните новый запрос.",
}


async def error(message, state, pending, exc):
    if exc.category == "confirmation_unavailable":
        pending["payload"].pop("confirmation", None)
        pending.pop("owned", None)
        pending.pop("displayed_statement_ids", None)
        pending["fields"] = ["product_truth"]
        await prompt_fields(message, state, pending)
        await send_text(message,
            "Предыдущие сведения для подтверждения недоступны. Введите актуальные сведения о продукте вручную или начните новый запрос.",
            reply_markup=keyboard([("Начать новый запрос", action(pending, "new")),
                ("Отмена", action(pending, "cancel"))]))
        return
    if exc.category == "confirmation_changed":
        pending["payload"].pop("confirmation", None)
        await send_text(message, "Содержимое сайта изменилось или повторное извлечение отличается. Подтвердите сведения заново.")
        if exc.owned_site and exc.owned_site.snapshot_id and exc.owned_site.candidates:
            await prompt_confirmation(message, state, pending, exc.owned_site)
        else:
            pending["fields"] = ["product_truth"]
            await prompt_fields(message, state, pending)
        return
    pending["phase"] = "retry" if exc.category in {"presentation", "unavailable", "temporary", "server", "invalid_response"} else "stopped"
    await save(state, pending, renew=True)
    buttons = [("Повторить", action(pending, "retry"))] if pending["phase"] == "retry" else []
    buttons += [("Начать новый запрос", action(pending, "new")), ("Отмена", action(pending, "cancel"))]
    recovery = ""
    if exc.category in {"unavailable", "temporary", "server", "invalid_response"}:
        recovery = "\nПосле перезапуска можно проверить сохранённый ответ (30 дней): /copilot_result " + pending["payload"]["request_key"]
    await send_text(message, ERRORS[exc.category] + recovery, reply_markup=keyboard(buttons))


async def execute(message, actor, state, pending, *, processing_text=None):
    pending["phase"] = "execute"
    await save(state, pending, renew=True)
    if processing_text is not None:
        try:
            await message.edit_text(processing_text, parse_mode=None, reply_markup=None)
        except TelegramAPIError:
            await error(message, state, pending, CopilotError("presentation"))
            return
    try:
        payload = dto.ExecuteRequest.model_validate(pending["payload"])
        response = await client.execute(actor, payload)
    except ValidationError:
        await error(message, state, pending, CopilotError("invalid_state"))
        return
    except CopilotError as exc:
        await error(message, state, pending, exc)
        return
    if isinstance(response, dto.NeedsInputResponse):
        pending["requirements"] = response.model_dump(mode="json")
        # Alternatives are OR groups, not a union of every module's questions.
        pending["fields"] = list(dict.fromkeys(response.alternatives[0])) or ["request_context"]
        owned = response.owned_site
        if owned and owned.outcome != "ACQUIRED":
            await send_text(message, {
                "UNSAFE_SOURCE": "Эту ссылку нельзя использовать как источник. Введите сведения о продукте вручную.",
                "SOURCE_UNAVAILABLE": "Сайт недоступен. Введите сведения о продукте вручную.",
                "EMPTY_CONTENT": "На странице не удалось найти сведения о продукте. Введите их вручную.",
                "CAPABILITY_UNAVAILABLE": "Извлечение сведений сайта временно недоступно. Введите их вручную.",
                "INVALID_EXTRACTION": "Не удалось надёжно извлечь сведения сайта. Введите их вручную.",
            }[owned.outcome])
        if owned and owned.snapshot_id and owned.candidates and "product_truth" in pending["fields"]:
            await prompt_confirmation(message, state, pending, owned)
        elif all(render.ALIASES.get(k, k) in dto.BusinessContext.model_fields for k in pending["fields"]):
            await prompt_fields(message, state, pending, grouped=True)
        else:
            pending["phase"] = "rewrite"
            await save(state, pending, renew=True)
            use_actions = response.code == "strategy_resources_unclear" or (
                response.code == "observed_metrics_incomplete" and response.actions
                and any(k not in render.FIELDS for group in response.alternatives for k in group))
            groups = (response.actions if use_actions else
                      ["; ".join(render.FIELDS.get(k, "Уточните задачу и исходные данные.") for k in group)
                       for group in response.alternatives])
            if response.code == "strategy_resources_unclear":
                text = "Дополните исходный запрос. Для другой задачи начните новый запрос /new.\n" + "\n".join(groups)
            else:
                text = "Чтобы продолжить, пришлите уточнённый запрос:\n" + "\nИЛИ\n".join(groups)
            if any(k in {"budget", "traffic", "cpl", "cpc"} for group in response.alternatives for k in group):
                text += "\nНапример: Рассчитай лиды при бюджете 10000 и CPL 500"
            await send_text(message, text, reply_markup=keyboard([("Отмена", action(pending, "cancel"))]))
        return
    if isinstance(response, dto.StartedResponse):
        # Keep references only. No local copy of authoritative workflow status.
        await state.update_data(copilot_run={"run_id": response.run_id, "status_url": response.status_url,
            "request_key": payload.request_key})
        await finish(state)
        await send_text(message, "Начал собирать стратегию. Анализ выполняется по шагам. "
            "Результат пришлю сюда автоматически, как только он будет готов — ничего нажимать не нужно. "
            "Кнопка ниже показывает текущий статус.", reply_markup=status_keyboard(response.run_id))
        return
    await finish(state)
    if isinstance(response, dto.ConversationResponse):
        from bot.handlers.chat import _send_to_backend
        await _send_to_backend(message, payload.message, actor_id=actor, request_key=payload.request_key,
            **({"context_version": payload.context_version} if payload.context_version is not None else {}))
    else:
        sections = render.calculation(response.calculation) if isinstance(response, dto.DirectResponse) else render.module(response.result)
        for section in sections:
            if section:
                await send_text(message, section)


async def receive(message, state: FSMContext):
    actor = message.from_user.id
    if message.chat.type != "private":
        await send_text(message, "Для работы с бизнес-контекстом откройте личный чат с ботом.")
        return
    if await seen(state, f"m:{message.message_id}"):
        return
    pending = (await state.get_data()).get("copilot_pending")
    if pending is None:
        assembled = (await state.get_data()).get("navigation_assembled")
        text = message.text
        if isinstance(assembled, dict) and assembled.get("message_id") == message.message_id:
            text = assembled["text"]
        await state.update_data(navigation_assembled=None)
        pending = dict(payload={"request_key": request_key(actor, message.chat.id, message.message_id),
            "message": text, "context": {}, "competitor_urls": [], "market_source_urls": [], "market_sources": []},
            original_message=message.text, nonce=secrets.token_hex(16), revision=0,
            fields=[], requirements=None, classified_urls=[], urls=[])
        if isinstance(assembled, dict) and assembled.get("message_id") == message.message_id:
            pending["payload"]["context_version"] = assembled["context_version"]
    elif pending["phase"] not in {"fields", "rewrite"}:
        await send_text(message, "Продолжите с помощью кнопок выше или начните новый запрос: /new")
        return
    supplied = urls(message)
    if (pending.get("phase") == "rewrite"
            and (pending.get("requirements") or {}).get("code") == "single_competitor_required"):
        if (len(supplied) != 1 or supplied[0] not in pending["payload"]["competitor_urls"]
                or not re.search(r"[^\W\d_]", URL.sub("", message.text))):
            await send_text(message, render.FIELDS["one_competitor_url"])
            return
        pending["payload"]["competitor_urls"] = supplied
    new_urls = [url for url in supplied if url not in pending["classified_urls"]]
    if any(len(url) > 2048 for url in new_urls) or len(new_urls) > 20:
        await send_text(message, "Пришлите не более 20 ссылок, каждая не длиннее 2048 символов.")
        return
    if new_urls:
        pending["urls"] = new_urls
        await prompt_urls(message, state, pending)
        return
    if pending.get("phase") == "fields":
        if not message.text.strip() or len(message.text) > 4000:
            await send_text(message, "Нужен непустой ответ длиной до 4000 символов.")
            return
        field = pending["fields"].pop(0)
        pending["payload"]["context"][render.ALIASES.get(field, field)] = message.text
        if pending["fields"]:
            await prompt_fields(message, state, pending)
            return
    elif pending.get("phase") == "rewrite":
        # API v1's deterministic calculator reads the whole message, not context.
        text = message.text
        if (pending.get("requirements") or {}).get("code") == "strategy_resources_unclear":
            text = pending["payload"]["message"] + "\n\nУточнение пользователя:\n" + text
            if len(text) > 12000:
                await send_text(message, "Запрос с уточнением длиннее 12000 символов. Сократите уточнение.")
                return
        pending["payload"]["message"] = text
    await execute(message, actor, state, pending)


async def reset(message, state, *, cancel=False):
    data = await state.get_data()
    await finish(state)
    if cancel and data.get("copilot_run"):
        await send_text(message, "Уточнения отменены. Уже запущенный анализ нельзя отменить из Telegram v1.")
    else:
        await send_text(message, "Запрос отменён." if cancel else "Напишите новый запрос одним сообщением.")


async def consume_keyboard(message, state, pending):
    await save(state, pending, renew=True)
    try:
        await message.edit_reply_markup(reply_markup=None)
    except TelegramAPIError:
        await error(message, state, pending, CopilotError("invalid_state"))
        return False
    return True


async def callback_action(callback, state):
    message = callback.message
    if message is None or message.chat.type != "private":
        await callback.answer("Откройте личный чат с ботом.")
        return
    pieces = callback.data.split(":")
    pending = (await state.get_data()).get("copilot_pending")
    if len(pieces) != 3 or not pending or pieces[1] != pending["token"] or await seen(state, f"c:{callback.id}"):
        await callback.answer("Действие устарело. Начните новый запрос: /new")
        return
    await callback.answer()
    name = pieces[2]
    if name in {"new", "cancel"}:
        await finish(state)
        try:
            await message.edit_reply_markup(reply_markup=None)
        except TelegramAPIError:
            pass  # The request is finished; reset still sends a usable next step.
        await reset(message, state, cancel=name == "cancel")
    elif name == "retry" and pending["phase"] == "retry":
        await execute(message, callback.from_user.id, state, pending,
            processing_text="Запрос принят. Продолжаю анализ…")
    elif pending["phase"] == "urls" and name in {"own", "competitor", "market", "skip"}:
        url = pending["urls"][0]
        payload = pending["payload"]
        if name in {"competitor", "market"}:
            key = "competitor_urls" if name == "competitor" else "market_source_urls"
            values = payload[key]
            if url not in values and len(values) >= 3:
                await send_text(message, "Можно использовать максимум 3 конкурента и 3 источника рынка. Выберите другую роль или не используйте ссылку.")
                return
            if url not in values:
                values.append(url)
        elif name == "own":
            if payload.get("owned_site_url") and payload["owned_site_url"] != url:
                await send_text(message, "Свой сайт уже выбран. Для другого сайта начните новый запрос: /new")
                return
            payload["owned_site_url"] = url
        pending["classified_urls"].append(url)
        pending["urls"].pop(0)
        if pending["urls"]:
            if not await consume_keyboard(message, state, pending):
                return
            await prompt_urls(message, state, pending)
        else:
            if name != "own":
                if not await consume_keyboard(message, state, pending):
                    return
            await execute(message, callback.from_user.id, state, pending,
                processing_text="Проверяю сайт и извлекаю сведения…" if name == "own" else None)
    elif pending["phase"] == "confirmation":
        if name == "manual":
            pending["payload"].pop("confirmation", None)
            pending["fields"] = ["product_truth"]
            pending["phase"] = "fields"
            if not await consume_keyboard(message, state, pending):
                return
            await prompt_fields(message, state, pending)
        elif name == "confirm":
            if not pending.get("displayed_statement_ids"):
                await send_text(message, "Введите сведения вручную или начните новый запрос: /new")
                return
            pending["payload"]["confirmation"] = {
                "snapshot_id": pending["owned"]["snapshot_id"],
                "statement_ids": pending["displayed_statement_ids"],
                "confirmed": True,
                "reference": "tg-confirm:" + hashlib.sha256(callback.id.encode()).hexdigest(),
            }
            await execute(message, callback.from_user.id, state, pending,
                processing_text="Подтверждение принято. Продолжаю анализ…")


def run_messages(response, *, title=None):
    """Telegram-sized (text, markup) pairs for a persisted run; shared by the status
    button and automatic delivery so both show the same accepted artifacts."""
    sections = render.run(response)
    if title and sections:
        sections = [sections[0] + "\nЗапрос: " + title, *sections[1:]]
    markup = status_keyboard(response.run_id) if response.status in {dto.RunStatus.QUEUED, dto.RunStatus.RUNNING} else None
    if response.strategy and response.status in {dto.RunStatus.COMPLETED, dto.RunStatus.COMPLETED_WITH_LIMITATIONS}:
        markup = keyboard([("Объяснить решение", run_callback(response.run_id).replace("cs:", "cm:", 1))])
    chunks = [chunk for section in sections for chunk in split_text(section)]
    return [(chunk, markup if i == len(chunks) - 1 else None) for i, chunk in enumerate(chunks)]


async def status(message, actor, run_id):
    try:
        response = await client.run(actor, run_id)
    except CopilotError as exc:
        await send_text(message, ERRORS.get(exc.category, ERRORS["server"]))
        return
    for text, markup in run_messages(response):
        await send_text(message, text, reply_markup=markup)


async def saved_result(message, actor, request_key):
    """Read a completed receipt only; recovery never delegates to generation."""
    try:
        response = await client.saved_execution(actor, request_key)
    except CopilotError as exc:
        await send_text(message, ERRORS.get(exc.category, ERRORS["server"]))
        return
    if isinstance(response, dto.StartedResponse):
        await status(message, actor, response.run_id)
    elif isinstance(response, dto.DirectResponse):
        for section in render.calculation(response.calculation):
            await send_text(message, section)
    elif isinstance(response, dto.ModuleResponse):
        for section in render.module(response.result):
            await send_text(message, section)
    elif isinstance(response, dto.ConversationResponse):
        await send_text(message, "Этот ключ относится к обычному чату. Сохранённого ответа Copilot для него нет; повторная генерация не запускалась.")
    else:
        await send_text(message, "Запрос требовал уточнения. Готовый результат ещё не сохранён. Для продолжения начните новый запрос: /new")


async def recent_runs(message, actor, *, offset=0):
    try:
        response = await client.recent(actor, offset=offset)
    except CopilotError as exc:
        await send_text(message, ERRORS.get(exc.category, ERRORS["server"]))
        return
    if not response.items:
        await send_text(message, "Сохранённых запросов на этой странице пока нет. Напишите новый запрос.")
        return
    labels = {
        dto.RunStatus.QUEUED: "В очереди", dto.RunStatus.RUNNING: "В работе",
        dto.RunStatus.COMPLETED: "Готово", dto.RunStatus.COMPLETED_WITH_LIMITATIONS: "Готово с ограничениями",
        dto.RunStatus.BLOCKED: "Нужны данные", dto.RunStatus.FAILED: "Не завершён",
    }
    buttons = [(f"{item.created_at:%d.%m %H:%M} UTC · {labels[item.status]} · {item.run_id[:8]}",
                run_callback(item.run_id)) for item in response.items]
    if response.next_offset is not None:
        buttons.append(("Более ранние запросы", f"cr:{response.next_offset}"))
    await send_text(message, "Ваши сохранённые запросы. Выберите запрос, чтобы проверить статус или снова получить результат.",
                    reply_markup=keyboard(buttons))
