"""Task-local accounting hooks shared by the existing provider transports."""
from contextlib import contextmanager
from contextvars import ContextVar
import logging

log = logging.getLogger(__name__)
_hooks = ContextVar("provider_usage_hooks", default=None)


@contextmanager
def observe_usage(hooks):
    token = _hooks.set(hooks)
    try:
        yield
    finally:
        _hooks.reset(token)


async def started(call_id, kind, requested_model, correlation=None):
    if (hooks := _hooks.get()) is not None:
        await hooks[0](call_id, kind, requested_model, correlation or {})
        return True
    return False


async def finished(call_id, response_status, data, *, sent, outcome):
    if (hooks := _hooks.get()) is not None:
        try:
            await hooks[1](call_id, response_status, data, sent, outcome)
        except Exception as error:
            # The durable started row still represents an unresolved provider call.
            # An accounting failure must not replay an already dispatched POST.
            log.error("Usage settlement failed call_id=%s error_type=%s", call_id, type(error).__name__)
