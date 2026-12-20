"""Share the bounded history timestamp contract across session read adapters."""

import datetime as dt
import re

MAX_TIMESTAMP_CHARS = 64
ISO_TIMESTAMP = re.compile(
    r"\A\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})\Z"
)


def valid_history_time(value: str | None) -> str | None:
    """Retain an aware ISO timestamp only; an invalid value is unavailable.

    Returns
    -------
    str or None
        The original safe timestamp or no usable history time.
    """
    if not isinstance(value, str) or len(value) > MAX_TIMESTAMP_CHARS:
        return None
    if ISO_TIMESTAMP.fullmatch(value) is None:
        return None
    try:
        parsed = dt.datetime.fromisoformat(value)
    except ValueError:
        return None
    return value if parsed.tzinfo is not None else None
