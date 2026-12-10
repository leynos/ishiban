"""Bounded retries for collector storage writes.

For example, ``retry_lifecycle_write`` waits for SQLite to recover before a
generation or health write advances the collector.
"""

import logging
import typing as typ

from sqlalchemy.exc import OperationalError

LOGGER = logging.getLogger("ishiban.collector")

if typ.TYPE_CHECKING:
    import collections.abc as cabc


async def retry_lifecycle_write(
    operation: typ.Literal["generation", "disconnected health"],
    write: cabc.Callable[[], cabc.Awaitable[int]],
    sleep: cabc.Callable[[float], cabc.Awaitable[None]],
) -> int:
    """Retry a generation or disconnect write before advancing.

    Returns
    -------
    int
        The acknowledged generation or health cursor.
    """
    retry_delay = 1.0
    while True:
        try:
            return await write()
        except OperationalError:
            LOGGER.warning(
                "Collector %s storage unavailable; retrying in %s seconds.",
                operation,
                retry_delay,
            )
            await sleep(retry_delay)
            retry_delay = min(retry_delay * 2, 30)
