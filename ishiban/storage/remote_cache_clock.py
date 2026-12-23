"""Wall-clock timestamps for rows in the disposable remote cache.

The remote cache keeps its own timestamp source. Journal annotations take the
store's injected clock instead, and cache freshness must not depend on it.
For example, ``utc_now_iso()`` returns ``"2026-12-13T09:30:00.123456Z"``.
"""

import datetime as dt


def cache_stamp(moment: dt.datetime) -> str:
    """Format one UTC instant so that stamps sort in time order.

    Reuse and backoff compare stamps as strings. The fraction therefore always
    has six digits, even on a whole second.

    Returns
    -------
    str
        For example, ``"2026-12-13T09:30:00.000000Z"``.
    """
    return moment.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def utc_now_iso() -> str:
    """Return the current UTC wall-clock time as an ISO-8601 string.

    Returns
    -------
    str
        UTC timestamp formatted with a trailing ``Z`` suffix.

    Examples
    --------
    >>> utc_now_iso().endswith("Z")
    True
    """
    return cache_stamp(dt.datetime.now(dt.UTC))
