"""Calculate the earliest eligible retry for a confirmed provider 429."""
from datetime import timedelta, timezone
from email.utils import parsedate_to_datetime


def retry_available_at(value, *, now, attempts, remaining=None):
    """Return a timestamp, or None when an explicit provider delay exceeds the deadline."""
    backoff = 5 * 2 ** (attempts - 1)
    delay = None
    if value:
        value = value.strip()
        if value.isascii() and value.isdigit():
            delay = float(value)
        else:
            try:
                retry_at = parsedate_to_datetime(value)
                if retry_at.tzinfo is None:
                    retry_at = retry_at.replace(tzinfo=timezone.utc)
                delay = (retry_at - now).total_seconds()
            except (ValueError, TypeError, OverflowError):
                pass
    if delay is None:
        return now + timedelta(seconds=backoff)
    delay = max(backoff, delay)
    if remaining is not None and delay >= remaining:
        return None
    try:
        return now + timedelta(seconds=delay)
    except OverflowError:
        return None
