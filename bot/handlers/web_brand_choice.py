"""Discovery and explicit selection of Web brands in the private bot chat."""
import re
from uuid import UUID

from aiogram import types
from aiogram.filters import CommandObject

from app.config import settings
from bot import backend
from bot.handlers.web_login import private_actor_message
from bot.handlers.web_shared_history import available as shared_history_available


def enabled(message):
    return (settings.WEB_API_ENABLED and settings.WEB_EMAIL_AUTH_ENABLED and settings.WEB_ACCOUNT_LINKING_ENABLED
            and settings.WEB_TELEGRAM_BRAND_SELECTION_ENABLED and private_actor_message(message))


def label(item):
    return str(item.get("brand_name") or item["name"])[:120]


async def web_brands(message: types.Message, command: CommandObject):
    if not enabled(message):
        return
    offset = (command.args or "0").strip()
    if not re.fullmatch(r"(0|[1-9][0-9]{0,3}0)", offset) or int(offset) > 10000:
        await message.answer("Откройте список командой /webbrands.")
        return
    try:
        result = await backend.request("GET", f"/internal/identity/linked-web-brands?offset={offset}", message.from_user.id)
    except backend.BackendError:
        await message.answer("Список недоступен. Проверьте связь с Brenvio в веб-кабинете.")
        return
    account_name = result.get("account_name")
    lines = [f"Аккаунт Brenvio — {account_name}" if account_name else "Подключённый аккаунт Brenvio"]
    if not result["items"]:
        lines.append("На этой странице нет активных Web-брендов.")
    for item in result["items"]:
        suffix = " · выбран" if item["project_id"] == result["selected_project_id"] else ""
        line = f"{label(item)}{suffix}"
        if item["ready"]:
            line += f"\n/webbrand {item['project_id']}"
        else:
            line += "\nЗаполните продукт, аудиторию и цель в Brenvio."
        if shared_history_available():
            line += f"\n/webthreads {item['project_id']}"
        lines.append(line)
    if result["next_offset"] is not None:
        lines.append(f"Следующая страница — /webbrands {result['next_offset']}")
    if result["selected_project_id"] is not None:
        lines.append("Снять выбор — /webbrand clear")
    await message.answer("\n\n".join(lines), parse_mode=None, protect_content=True)


async def web_brand(message: types.Message, command: CommandObject):
    if not enabled(message):
        return
    args = (command.args or "").split()
    actor = message.from_user.id
    path = "/internal/identity/linked-web-brand-selection"
    try:
        if args == ["clear"]:
            await backend.request("DELETE", path, actor)
            await message.answer("Выбор Web-бренда снят.")
            return
        if len(args) == 1:
            project = UUID(args[0])
            result = await backend.request("GET", f"/internal/identity/linked-web-brands/{project}", actor)
            if not result["ready"]:
                await message.answer("Заполните продукт, аудиторию и цель этого бренда в Brenvio.")
                return
            text = f"Сохранить выбор «{label(result)}»?\n/webbrand confirm {project} {result['brand_version']}"
            await message.answer(text, parse_mode=None, protect_content=True)
            return
        if len(args) == 3 and args[0] == "confirm" and re.fullmatch(r"[1-9][0-9]{0,18}", args[2]):
            result = await backend.request("PUT", path, actor, payload={
                "project_id": str(UUID(args[1])), "brand_version": int(args[2]), "confirm": True,
            })
            note = " Этот бренд будет использоваться в новых запросах." if settings.WEB_TELEGRAM_BRAND_GENERATION_ENABLED else ""
            await message.answer(f"Выбор «{label(result)}» сохранён.{note}", parse_mode=None, protect_content=True)
            return
    except (ValueError, backend.BackendError):
        await message.answer("Не удалось сохранить или открыть бренд. Проверьте список /webbrands.")
        return
    await message.answer("Для выбора откройте /webbrands.")
