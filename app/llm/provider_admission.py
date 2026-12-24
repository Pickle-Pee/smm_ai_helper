"""Request-local admission callback shared by text and image transports."""
from collections.abc import Awaitable, Callable
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from typing import NamedTuple

import anyio

from app.config import settings


class RuntimeIdentity(NamedTuple):
    policy: str
    operation: str
    binding: str
    images: int = 0


_admission: ContextVar[tuple[Callable[[], Awaitable[str | RuntimeIdentity | None]], bool, bool] | None] = ContextVar(
    "provider_admission", default=None,
)


class ProviderDispatchPaused(RuntimeError):
    """The operator stopped admission to paid provider operations."""


class ProviderBusy(ProviderDispatchPaused):
    """The dispatch wait expired without reserving the requested POST."""


class ProviderBudgetExhausted(ProviderDispatchPaused):
    """The reviewed limit cannot cover the next attempt."""


class ProviderSpendUnknown(ProviderDispatchPaused):
    """The series has a hold that cannot be retried online."""


class ProviderJournalUnavailable(ProviderDispatchPaused):
    """The independent expenditure record could not be verified."""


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
_parent = ContextVar("native_parent", default=None)


def native_parent(stage, call):
    if has_native_admission() and stage in {"facts", "brief"}:
        _parent.set((stage, call))


def native_derivation(stage, value):
    """Only the server assembler can bind the derived slot in this request."""
    if has_native_admission() and (parent := _parent.get()) and parent[0] == stage:
        from app.llm.spend_journal import digest

        _parent.set((stage, parent[1], digest(value)))


def derived_parent(stage, value):
    from app.llm.spend_journal import digest

    if has_native_admission() and (parent := _parent.get()) and len(parent) == 3:
        if parent[0] == stage and parent[2] == digest(value):
            return parent[1]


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
    lineage = _parent.set(None)
    try:
        with provider_admission(approved):
            yield
    finally:
        _parent.reset(lineage)
        _native.reset(token)


def native_fixture(actor, payload, lane, reference):
    """Bind a claimed native request. Dedicated QA always requires a fixture."""
    if lane not in {"chat", "intent", "image"} or not getattr(payload, "request_key", None):
        return nullcontext()
    if not settings.WEB_WORKSPACE_LIVE_SYNTHETIC_STAGING:
        from app.llm.spend_journal import runtime_operation

        route = "image" if lane == "image" else "telegram"
        message = payload.text if lane == "chat" else payload.message
        binding = payload.model_dump(mode="json") if lane == "image" else [
            message, getattr(payload, "context_version", None)]
        images = max(1, min(payload.variants, 3)) if lane == "image" else 0
        return runtime_operation(route, ["telegram", actor, payload.request_key], [binding, reference], images=images)
    if reference is not None or has_provider_admission():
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
