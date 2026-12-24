"""Calculate the earliest eligible retry for a confirmed provider 429."""
from datetime import timedelta, timezone
from email.utils import parsedate_to_datetime


def ambiguous_response(response):
    """A refusal cannot authorize replay if it also reports generation."""
    if response.status_code == 408 or response.status_code >= 500:
        return True
    if response.status_code not in (400, 403, 429) or not response.content:
        return False
    try:
        body = response.json()
    except ValueError:
        # Legacy organization verification refusals may be plain text.
        return response.status_code != 403 or not response.headers.get("content-type", "").startswith("text/plain")
    return not isinstance(body, dict) or any(
        body.get(key) is not None for key in ("usage", "output", "output_text", "id", "status", "data")
    )


def confirmed_refusal(response):
    """Only this envelope is a retry-eligible refusal in the spend journal."""
    if response.status_code != 429 or ambiguous_response(response):
        return False
    try:
        error = response.json().get("error")
    except (ValueError, AttributeError):
        return False
    return isinstance(error, dict) and error.get("code") == "rate_limit_exceeded"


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
