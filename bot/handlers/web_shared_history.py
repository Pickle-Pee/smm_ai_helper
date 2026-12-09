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
    if not page["items"]:
        lines.append("Сохранённых сообщений нет.")
    for item in page["items"]:
        label = "Вы" if item["role"] == "user" else "Brenvio"
        text = item["text"] or "Откройте сохранённый результат в веб-кабинете."
        lines.append(f"{label}\n{text}")
    if page["prev_before_seq"] is not None:
        lines.append(f"Более ранние сообщения — /webthread {thread} {page['prev_before_seq']}")
    for chunk in split_text("\n\n".join(lines)):
        await message.answer(chunk, parse_mode=None, protect_content=True)
