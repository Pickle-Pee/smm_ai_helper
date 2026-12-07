"""Request-local admission callback shared by text and image transports."""
from collections.abc import Awaitable, Callable
from contextlib import contextmanager
from contextvars import ContextVar


_admission: ContextVar[Callable[[], Awaitable[None]] | None] = ContextVar(
    "provider_admission", default=None,
)


@contextmanager
def provider_admission(check):
    token = _admission.set(check)
    try:
        yield
    finally:
        _admission.reset(token)


def has_provider_admission():
    return _admission.get() is not None


async def check_provider_admission():
    if (check := _admission.get()) is not None:
        await check()
