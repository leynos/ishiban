"""Timestamps for rows in the disposable remote cache.

The remote cache owns its time source, separate from the journal's clock.
Freshness, expiry and backoff all read the store's one ``CacheClock``, so a test
can move time without waiting. For example, ``CacheClock().now_iso()`` returns
``"2026-12-13T09:30:00.123456Z"``.
"""

import dataclasses as dc
import datetime as dt
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc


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


def _utc_now() -> dt.datetime:
    """Read the system clock in UTC.

    Returns
    -------
    datetime.datetime
        Current time with a UTC offset.
    """
    return dt.datetime.now(dt.UTC)


@dc.dataclass(frozen=True, slots=True)
class CacheClock:
    """Stamp cache rows from one replaceable time source.

    ``read`` must return UTC instants. For example,
    ``CacheClock(lambda: moment)`` holds the cache at ``moment``.
    """

    read: cabc.Callable[[], dt.datetime] = _utc_now

    def now_iso(self) -> str:
        """Stamp the current instant.

        Returns
        -------
        str
            Cache timestamp with a trailing ``Z``.

        Examples
        --------
        >>> CacheClock().now_iso().endswith("Z")
        True
        """
        return cache_stamp(self.read())

    def after_iso(self, seconds: int) -> str:
        """Stamp the instant ``seconds`` from now, such as an expiry.

        Returns
        -------
        str
            Cache timestamp with a trailing ``Z``.
        """
        return cache_stamp(self.read() + dt.timedelta(seconds=seconds))
