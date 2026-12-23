"""Request-local admission callback shared by text and image transports."""
from collections.abc import Awaitable, Callable
from contextlib import contextmanager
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
