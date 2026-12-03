"""Shared parsing for timestamps read from Lody output and the local journal.

Reuse ``parse_aware_timestamp`` wherever an ISO-8601 string must identify one
instant. Stricter callers, such as the session-show reader, apply their own
length and shape limits first; this module decides only whether the value has
an explicit offset.
"""

import datetime as dt


def parse_aware_timestamp(value: str) -> dt.datetime | None:
    """Parse an ISO-8601 timestamp that carries an explicit UTC offset.

    A naive value cannot be compared with another instant, so it is rejected
    rather than assumed to be UTC.

    Returns
    -------
    datetime.datetime or None
        The aware instant, or ``None`` for malformed or naive input.

    Examples
    --------
    >>> parse_aware_timestamp("2026-12-03T10:00:00.000+00:00").hour
    10
    >>> parse_aware_timestamp("2026-12-03T10:00:00") is None
    True
    >>> parse_aware_timestamp("yesterday") is None
    True
    """
    try:
        parsed = dt.datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None
