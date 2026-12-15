"""Shared credentials and actor mapping for trusted backend requests."""
import asyncio
import re
from io import BytesIO

import httpx
from PIL import Image

from app.config import BotScope, settings
from app.services.image_storage import MAX_STORED_IMAGE_BYTES

MAX_IMAGE_BYTES = MAX_STORED_IMAGE_BYTES


class BackendError(RuntimeError):
    pass


class RejectedProjectReply(BackendError):
    """Completed Mentor response failed validation."""

    hint = ("Ответ наставника не прошёл проверку и не сохранён. Вызов модели мог быть оплачен. "
            "Автоматического повтора не будет.")


ONBOARDING_REQUIRED = "Чтобы начать запрос, завершите анкету через /start."
WEB_BRAND_ERRORS = {
    "web_brand_context_unavailable": "Выбранный Web-бренд недоступен. Проверьте список /webbrands.",
    "web_brand_unsupported": "Для этого действия выберите обычный Telegram-контекст командой /webbrand clear.",
    "web_brand_changed": "Контекст бренда изменился. Выберите бренд в /webbrands и начните новую задачу.",
}
EMPTY_RESPONSES = {
    ("POST", "/internal/identity/web-login-confirm"),
    ("POST", "/internal/identity/account-link-prove"),
    ("DELETE", "/internal/identity/linked-web-brand-selection"),
}


def needs_onboarding(response: httpx.Response) -> bool:
    if response.status_code != 409:
        return False
    try:
        body = response.json()
        return isinstance(body, dict) and body.get("detail") == "onboarding_required"
    except ValueError:
        return False


def web_brand_error(response: httpx.Response) -> str | None:
    if response.status_code != 409:
        return None
    try:
        body = response.json()
    except ValueError:
        return None
    detail = body.get("detail") if isinstance(body, dict) else None
    return detail if isinstance(detail, str) and detail in WEB_BRAND_ERRORS else None


def web_brand_hint(response: httpx.Response) -> str | None:
    code = web_brand_error(response)
    return WEB_BRAND_ERRORS[code] if code else None


def validate_configuration():
    from aiogram.utils.token import validate_token, TokenValidationError
    try:
        url = httpx.URL(settings.API_BASE_URL)
        if (url.scheme not in ("http", "https") or not url.host or url.userinfo
                or url.query or url.fragment or not settings.BOT_BACKEND_TOKEN.strip()):
            raise ValueError()
        validate_token(settings.TELEGRAM_BOT_TOKEN)
    except (ValueError, TypeError, httpx.InvalidURL, TokenValidationError):
        raise ValueError("Bot requires a valid API_BASE_URL, BOT_BACKEND_TOKEN and TELEGRAM_BOT_TOKEN") from None


async def validate_onboarding_configuration():
    config = await request("GET", "/workflows/onboarding/config", None)
    if config != {"signature": settings.telegram_onboarding_signature()}:
        raise RuntimeError("Telegram onboarding configuration differs between bot and backend")


def actor_headers(telegram_id: int, *, scope: BotScope = "actor") -> dict[str, str]:
    return {**service_headers(scope), "X-Telegram-User-ID": str(telegram_id)}


def service_headers(scope: BotScope = "actor") -> dict[str, str]:
    headers = {"Authorization": f"Bearer {settings.bot_token(scope)}"}
    token = settings.RELEASE_BARRIER_TOKEN.get_secret_value()
    if token:
        headers["X-Release-Barrier-Token"] = token
    return headers


async def request(method, path, actor_id, *, payload=None):
    # Case dialogue may wait behind a prior turn (40s) and then generate (30s).
    # Keep the HTTP wait bounded while allowing the backend's own limits to win.
    timeout = 75 if method.upper() == "POST" and (re.fullmatch(
        r"/copilot/runs/[0-9a-f]{64}/mentor/questions", path)
        or re.fullmatch(r"/internal/identity/linked-web-threads/[0-9a-f-]{36}/messages", path)
        or path == "/projects/context/messages") else 10
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            scope: BotScope = "identity" if path.startswith("/internal/identity/") else "actor"
            headers = service_headers(scope) if actor_id is None else actor_headers(actor_id, scope=scope)
            response = await client.request(method, settings.API_BASE_URL.rstrip("/") + path,
                                            headers=headers, json=payload)
    except httpx.HTTPError as exc:
        raise BackendError("Ответ сервера не получен. Запрос мог быть принят; проверьте /runs перед повтором."
            if method.upper() in {"POST", "PATCH", "PUT"}
            else "Сервер временно недоступен. Повторите просмотр позже.") from exc
    if needs_onboarding(response):
        raise BackendError(ONBOARDING_REQUIRED)
    if hint := web_brand_hint(response):
        raise BackendError(hint)
    if (method.upper() == "POST" and response.status_code == 503 and (
            path == "/projects/context/messages" or re.fullmatch(r"/copilot/runs/[0-9a-f]{64}/mentor/questions", path))):
        try:
            error = response.json()
        except ValueError:
            error = None
        if isinstance(error, dict) and error.get("code") == "execution_invalid":
            raise RejectedProjectReply()
    if response.status_code >= 400:
        messages = {
            401: "Не удалось подтвердить доступ к серверу. Обратитесь к администратору.",
            403: "Доступ к этому действию запрещён.",
            404: "Сохранённый результат не найден или недоступен.",
            409: "Действие конфликтует с текущим состоянием. Проверьте статус проекта.",
            429: "Слишком много запросов. Повторите команду позже.",
        }
        raise BackendError(messages.get(response.status_code,
            "Сервер временно недоступен. Проверьте статус проекта перед повтором."
            if response.status_code >= 500 else "Проверьте формат команды и повторите запрос."))
    if (method.upper(), path) in EMPTY_RESPONSES:
        if response.status_code != 204:
            raise BackendError("Сервер не подтвердил операцию.")
        return None
    try:
        data = response.json()
        if not isinstance(data, (dict, list)):
            raise ValueError()
        resource = path.partition("?")[0]
        if resource == "/workflows" or (resource.startswith("/workflows/") and resource not in {
            "/workflows/profile", "/workflows/onboarding", "/workflows/onboarding/name",
            "/workflows/onboarding/config",
        }):
            from bot.workflow_contracts import validate_runs, validate_workflow
            return validate_runs(data) if path == "/workflows" and method.upper() == "GET" else validate_workflow(data)
        return data
    except ValueError as exc:
        raise BackendError("Сервер вернул некорректный ответ. Проверьте статус проекта позже.") from exc


def _verified_png(data: bytes) -> bytes:
    # Validate the archive bytes without re-encoding them for Telegram.
    with Image.open(BytesIO(data), formats=["PNG"]) as image:
        image.verify()
    return data


async def fetch_image(client, url: str, actor_id: int) -> bytes:
    """Fetch only owned backend image resources with bounded time and memory.

    All supported image producers return /images/{id}.png. Never forward the
    trusted service credentials to a model-supplied URL or a redirect target.
    """
    try:
        if not isinstance(url, str):
            raise ValueError()
        base = httpx.URL(settings.API_BASE_URL.rstrip("/"))
        target = httpx.URL(url)
        if target.is_relative_url:
            if target.host or not url.startswith("/images/"):
                raise ValueError()
            target = httpx.URL(str(base).rstrip("/") + url)
        if ((target.scheme, target.host, target.port) != (base.scheme, base.host, base.port)
                or target.userinfo or target.query or target.fragment
                or not re.fullmatch(re.escape(base.path.rstrip("/")) + r"/images/[A-Za-z0-9_-]+\.png", target.path)):
            raise ValueError()
        async with asyncio.timeout(30):
            async with client.stream("GET", target, headers=actor_headers(actor_id), follow_redirects=False) as response:
                if response.status_code != 200:
                    raise BackendError("Не удалось получить сохранённое изображение. Повторите просмотр позже.")
                length = response.headers.get("content-length")
                if length is not None and int(length) > MAX_IMAGE_BYTES:
                    raise ValueError()
                data = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=64 * 1024):
                    if len(data) + len(chunk) > MAX_IMAGE_BYTES:
                        raise ValueError()
                    data.extend(chunk)
                if response.headers.get("content-type", "").partition(";")[0].strip().lower() != "image/png":
                    raise ValueError()
                return await asyncio.to_thread(_verified_png, bytes(data))
    except (ValueError, TypeError, SyntaxError, OSError, Image.DecompressionBombError, httpx.HTTPError) as exc:
        raise BackendError("Не удалось загрузить изображение: недоступный адрес, файл или превышен размер.") from exc
