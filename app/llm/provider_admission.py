"""Request-local admission callback shared by text and image transports."""
from collections.abc import Awaitable, Callable
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar

import anyio

from app.config import settings


_admission: ContextVar[tuple[Callable[[], Awaitable[str | None]], bool, bool] | None] = ContextVar(
    "provider_admission", default=None,
)


class ProviderDispatchPaused(RuntimeError):
    """The operator stopped admission to paid provider operations."""


def _file_allows_dispatch(path: str) -> bool:
    try:
        with open(path, "rb") as state:
            return state.read(16) == b"open\n"
    except OSError:
        return False


@contextmanager
def provider_admission(check, *, workspace=False, synthetic=False):
    token = _admission.set((check, workspace, synthetic) if check is not None else None)
    try:
        yield
    finally:
        _admission.reset(token)


_native = ContextVar("native_fixture", default=False)


def has_native_admission():
    return has_provider_admission() and _native.get() is _admission.get()[0]


def native_digest(actor, lane, message, options):
    from app.llm.spend_journal import digest

    return digest(["native.v1", actor, lane, message, options])


@contextmanager
def _native_scope(source):
    async def approved():
        if source not in settings.WEB_WORKSPACE_STAGING_INPUT_SHA256:
            raise ProviderDispatchPaused("Unapproved native fixture")
        return source

    token = _native.set(approved)
    try:
        with provider_admission(approved):
            yield
    finally:
        _native.reset(token)


def native_fixture(actor, payload, lane, reference):
    """Only direct keyed synthetic QA. Exact wire approval is additionally mandatory."""
    if not settings.WEB_WORKSPACE_LIVE_SYNTHETIC_STAGING or reference is not None or has_provider_admission():
        return nullcontext()
    if lane not in {"chat", "intent", "image"} or not payload.request_key:
        return nullcontext()
    if lane == "image":
        if payload.variants != 1 or payload.brand is not None or payload.overlay is not None:
            return nullcontext()
        options = [payload.platform, payload.use_case, payload.variants]
        message = payload.message
    else:
        if lane == "chat":
            if payload.attachments or payload.user_id != f"tg:{actor}":
                return nullcontext()
            message = payload.text
        else:
            if payload.model_fields_set - {"message", "request_key", "context_version"}:
                return nullcontext()
            message = payload.message
        lane, options = "conversation", [payload.context_version]
    return _native_scope(native_digest(actor, lane, message, options))


def has_provider_admission():
    return _admission.get() is not None


def has_workspace_admission():
    admission = _admission.get()
    return admission is not None and admission[1]


def has_synthetic_workspace_admission():
    admission = _admission.get()
    return admission is not None and admission[1] and admission[2]


async def check_provider_admission():
    if not settings.PROVIDER_DISPATCH_ENABLED:
        raise ProviderDispatchPaused("Provider dispatch is paused")
    file = settings.PROVIDER_DISPATCH_STATE_FILE
    if file and not await anyio.to_thread.run_sync(_file_allows_dispatch, file):
        raise ProviderDispatchPaused("Provider dispatch is paused")
    return await check_request_scope()


async def check_request_scope():
    """Revalidate the caller for local processing without opening provider dispatch."""
    if (admission := _admission.get()) is not None:
        return await admission[0]()
