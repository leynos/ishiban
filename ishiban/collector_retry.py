"""Bounded retries for collector storage writes.

For example, ``retry_lifecycle_write`` waits for SQLite to recover before a
generation or health write advances the collector.
"""

import logging
import typing as typ

from ishiban.storage.collector_boundary import StorageUnavailableError, storage_call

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
    attempt = 0
    while True:
        try:
            return await storage_call(write())
        except StorageUnavailableError:
            attempt += 1
            LOGGER.warning(
                "Collector %s storage unavailable; retrying in %s seconds attempt=%s.",
                operation,
                retry_delay,
                attempt,
            )
            await sleep(retry_delay)
            retry_delay = min(retry_delay * 2, 30)
