"""Private Telegram proof for a Web account link. The browser owns final confirmation."""
import re

from aiogram import types
from aiogram.filters import CommandObject

from app.config import settings
from bot import backend
from bot.handlers.web_login import private_actor_message


async def link_account(message: types.Message, command: CommandObject):
    if (not settings.WEB_API_ENABLED or not settings.WEB_EMAIL_AUTH_ENABLED
            or not settings.WEB_ACCOUNT_LINKING_ENABLED or not private_actor_message(message)):
        return
    actor = message.from_user.id
    token = (command.args or "").strip()
    if token and not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        await message.answer("Отправьте команду целиком, как она показана в Brenvio.")
        return
    try:
        if token:
            await backend.request("POST", "/internal/identity/account-link-prove", actor, payload={"token": token})
            await message.answer("Telegram подтверждён. Проверьте сведения о связи и подтвердите её в браузере.")
            return
        result = await backend.request("POST", "/internal/identity/account-link-issue", actor)
        url = result.get("url") if isinstance(result, dict) else None
        prefix = settings.WEB_APP_ORIGIN + "/link#t="
        if not isinstance(url, str) or not re.fullmatch(re.escape(prefix) + r"[A-Za-z0-9_-]{43}", url):
            raise backend.BackendError("Invalid account link")
    except backend.BackendError:
        await message.answer("Связь сейчас недоступна. Проверьте свой аккаунт и запросите новую ссылку.")
        return
    await message.answer(url, parse_mode=None, disable_web_page_preview=True, protect_content=True)
