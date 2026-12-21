"""Protect short, fenced result transactions after external work has ended."""
import asyncio
from functools import wraps

from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError


async def complete_before_cancel(write):
    """Drain a local write on caller cancellation, then propagate cancellation."""
    task = asyncio.create_task(write)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        # Never leave an unobserved background writer or replace cancellation
        # with a secondary persistence error. Bound shutdown even on lock loss.
        try:
            async with asyncio.timeout(5):
                await task
        except (Exception, asyncio.CancelledError):
            pass
        raise


async def retry_fenced_write(write, *args, **kwargs):
    """Retry a DB-only, owner-checked transaction inside an existing cancellation shield."""
    try:
        return await write(*args, **kwargs)
    except DBAPIError as error:
        if not error.connection_invalidated and not isinstance(error, (OperationalError, InterfaceError)):
            raise
    return await write(*args, **kwargs)


def fenced_result_write(write):
    """Only for DB-only writes rechecking the durable owner under lock.

    A lost COMMIT acknowledgement can leave the row terminal. The second
    transaction must then refuse to overwrite it. Replay reads the saved row.
    """
    @wraps(write)
    async def wrapped(*args, **kwargs):
        return await complete_before_cancel(retry_fenced_write(write, *args, **kwargs))

    return wrapped
