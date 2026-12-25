"""Read explicitly shared Workspace dialogue in a private bot chat."""

import re
from urllib.parse import urlencode
from uuid import UUID

from aiogram import types
from aiogram.filters import CommandObject

from app.config import settings
from bot import backend
from bot.handlers.web_login import private_actor_message
from bot.rendering import split_text


PATH = "/internal/identity/linked-web-threads"


def available():
    return (settings.WEB_API_ENABLED and settings.WEB_EMAIL_AUTH_ENABLED and settings.WEB_ACCOUNT_LINKING_ENABLED
            and settings.WEB_WORKSPACE_ENABLED and settings.WEB_SHARED_HISTORY_ENABLED)


def selector(command):
    values = (command.args or "").split()
    if not values or len(values) > 2:
        raise ValueError()
    resource_id = UUID(values[0])
    cursor = None
    if len(values) == 2:
        if not re.fullmatch(r"[0-9]{1,19}", values[1]):
            raise ValueError()
        cursor = int(values[1])
    return resource_id, cursor


async def web_threads(message: types.Message, command: CommandObject):
    if not available() or not private_actor_message(message):
        return
    try:
        project, offset = selector(command)
    except ValueError:
        await message.answer("Выберите проект в /webbrands или введите /webthreads <проект>.")
        return
    query = urlencode({"project_id": project, "offset": offset or 0, "limit": 10})
    try:
        page = await backend.request("GET", f"{PATH}?{query}", message.from_user.id)
    except backend.BackendError:
        await message.answer("Диалоги недоступны. Проверьте проект и подключение Telegram в Brenvio.")
        return
    if not page["items"]:
        await message.answer("На этой странице нет диалогов, открытых для Telegram.")
        return
    lines = ["Диалоги Brenvio", *(f"{thread['title']}\n/webthread {thread['id']}" for thread in page["items"])]
    if page["next_offset"] is not None:
        lines.append(f"Следующая страница — /webthreads {project} {page['next_offset']}")
    for chunk in split_text("\n\n".join(lines)):
        await message.answer(chunk, parse_mode=None, protect_content=True)


async def web_thread(message: types.Message, command: CommandObject):
    if not available() or not private_actor_message(message):
        return
    try:
        thread, before = selector(command)
    except ValueError:
        await message.answer("Выберите диалог в списке /webthreads.")
        return
    params = {"limit": 4}
    if before is not None:
        params["before_seq"] = before
    try:
        page = await backend.request("GET", f"{PATH}/{thread}/messages?{urlencode(params)}", message.from_user.id)
    except backend.BackendError:
        await message.answer("Диалог недоступен. Проверьте разрешение на просмотр в Brenvio.")
        return
    lines = [page["thread"]["title"]]
    if page["thread"].get("source_channel") == "telegram":
        lines.append(f"Исходная переписка — /websource {thread}")
    if not page["items"]:
        lines.append("Сохранённых сообщений нет.")
    links = []
    for item in page["items"]:
        label = "Brenvio"
        if item["role"] == "user":
            label = "Из Telegram" if item.get("source_channel") == "telegram" else "Из Web"
        text = item["text"] or "Откройте сохранённый результат в веб-кабинете."
        lines.append(f"{label}\n{text}")
        if item.get("result_kind") and item["text"]:
            links.append(f"Полный результат {item['seq']} — /webresult {thread} {item['seq']}")
    if page["prev_before_seq"] is not None:
        lines.append(f"Более ранние сообщения — /webthread {thread} {page['prev_before_seq']}")
    if settings.workspace_telegram_continuation_enabled():
        lines.append(f"При разрешённом продолжении — /webreply {thread} <сообщение>")
    for chunk in split_text("\n\n".join(lines)):
        await message.answer(chunk, parse_mode=None, protect_content=True)
    if links:
        await message.answer("\n".join(links), parse_mode=None, protect_content=True)


async def web_result(message: types.Message, command: CommandObject):
    if not available() or not private_actor_message(message):
        return
    try:
        thread, seq, *rest = (command.args or "").split()
        thread = UUID(thread)
        if len(rest) > 1 or not all(re.fullmatch(r"[1-9][0-9]{0,18}", n) for n in (seq, *rest)):
            raise ValueError()
        page = int(rest[0]) if rest else 1
        result = await backend.request("GET", f"{PATH}/{thread}/results?seq={seq}&page={page}", message.from_user.id)
    except (ValueError, backend.BackendError):
        await message.answer("Результат недоступен. Проверьте доступ и номер страницы в /webthread.")
        return
    pages = result["pages"]
    lines = [f"Страница {page} из {pages}", result["text"]]
    if page > 1:
        lines.append(f"Назад — /webresult {thread} {seq} {page - 1}")
    if page < pages:
        lines.append(f"Далее — /webresult {thread} {seq} {page + 1}")
    lines.append(f"К диалогу — /webthread {thread}")
    await message.answer("\n\n".join(lines), parse_mode=None, protect_content=True)


async def send_continuation_result(message, thread, result):
    if result["text"]:
        text = result["text"]
    elif result["state"] in {"running", "pending"}:
        text = f"Сообщение принято. Статус — /webstatus {thread} {result['message_id']}"
    elif result["state"] == "needs_input":
        text = "Для запроса нужны уточнения. Откройте диалог в Brenvio."
    else:
        text = "Ответ сейчас недоступен. Проверьте историю диалога в Brenvio."
    for chunk in split_text(text):
        await message.answer(chunk, parse_mode=None, protect_content=True)
    if result["text"] and "Ответ сокращён." in text:
        await message.answer(f"Открыть полную версию через /webthread {thread}", parse_mode=None, protect_content=True)


async def web_reply(message: types.Message, command: CommandObject):
    if not settings.workspace_telegram_continuation_enabled() or not private_actor_message(message):
        return
    try:
        raw_thread, text = (command.args or "").split(maxsplit=1)
        thread = UUID(raw_thread)
    except ValueError:
        await message.answer("Введите /webreply <диалог> <сообщение>.")
        return
    try:
        result = await backend.request("POST", f"{PATH}/{thread}/messages", message.from_user.id, payload={
            "telegram_message_id": message.message_id, "text": text,
        })
    except backend.BackendError:
        await message.answer(f"Ответ не подтверждён. Проверьте разрешение в Brenvio и историю /webthread {thread}.")
        return
    await send_continuation_result(message, thread, result)


async def web_status(message: types.Message, command: CommandObject):
    if not settings.workspace_telegram_continuation_enabled() or not private_actor_message(message):
        return
    try:
        thread, identity = (UUID(value) for value in (command.args or "").split())
    except ValueError:
        await message.answer("Откройте статус командой /webstatus <диалог> <сообщение>.")
        return
    try:
        result = await backend.request("GET", f"{PATH}/{thread}/messages/{identity}", message.from_user.id)
    except backend.BackendError:
        await message.answer("Сообщение недоступно. Проверьте разрешение на продолжение в Brenvio.")
        return
    await send_continuation_result(message, thread, result)


async def web_source(message: types.Message, command: CommandObject):
    if not settings.workspace_telegram_origin_enabled() or not private_actor_message(message):
        return
    try:
        thread, before = selector(command)
    except ValueError:
        await message.answer("Откройте исходную переписку командой /websource <диалог>.")
        return
    params = {"limit": 4}
    if before is not None:
        params["before_id"] = before
    try:
        page = await backend.request("GET", f"{PATH}/{thread}/telegram-origin?{urlencode(params)}", message.from_user.id)
    except backend.BackendError:
        await message.answer("Исходная переписка недоступна. Проверьте подключение в Brenvio.")
        return
    lines = ["Исходный диалог Telegram"]
    for item in page["items"]:
        label = "Пользователь Telegram" if item["role"] == "user" else "Brenvio"
        lines.append(f"{label}\n{item['text']}")
    if page["previous_before_id"] is not None:
        lines.append(f"Более ранние сообщения — /websource {thread} {page['previous_before_id']}")
    for chunk in split_text("\n\n".join(lines)):
        await message.answer(chunk, parse_mode=None, protect_content=True)
