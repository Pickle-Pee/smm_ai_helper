"""Request-local admission callback shared by text and image transports."""
from collections.abc import Awaitable, Callable
from contextlib import contextmanager
from contextvars import ContextVar


_admission: ContextVar[tuple[Callable[[], Awaitable[None]], bool, bool] | None] = ContextVar(
    "provider_admission", default=None,
)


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
    if (admission := _admission.get()) is not None:
        await admission[0]()
