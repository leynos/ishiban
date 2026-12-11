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

    from ishiban.domain import Envelope
    from ishiban.storage import Store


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


async def stop_if_confirmed(
    store: Store, generation: int, *, has_confirmed_generation: bool
) -> None:
    """Avoid a stale stopped write after an unacknowledged generation.

    For example, cancellation after a lost generation acknowledgement leaves
    the committed connecting state visible as a partial outcome.
    """
    if not has_confirmed_generation:
        LOGGER.warning("Collector stopped health skipped; generation unconfirmed.")
        return
    try:
        await store.health("stopped", generation)
    except OperationalError:
        LOGGER.warning("Collector stopped health could not be persisted.")


async def publish_refresh_failure(
    store: Store,
    generation: int,
    *,
    is_initial: bool,
    retry_delay: float,
) -> None:
    """Publish catalogue storage trouble before the next bounded retry."""
    LOGGER.warning(
        "Catalogue storage unavailable; retrying in %s seconds.", retry_delay
    )
    state = "catalogue_ready" if is_initial else "following"
    try:
        await store.health(
            state,
            generation,
            "Catalogue storage unavailable; retrying.",
        )
    except OperationalError:
        LOGGER.warning("Catalogue storage warning could not be persisted.")


async def ingest_with_retry(
    store: Store,
    record: tuple[Envelope, bytes],
    *,
    generation: int,
    sleep: cabc.Callable[[float], cabc.Awaitable[None]],
) -> None:
    """Retain one decoded observer record until its commit is acknowledged.

    For example, a lost acknowledgement repeats the same stream identity and
    sequence; journal deduplication preserves one committed event.
    """
    event, line = record
    retry_delay = 1.0
    while True:
        try:
            await store.ingest(event, generation, raw=line)
        except OperationalError:
            LOGGER.warning(
                "Observer storage unavailable; retrying in %s seconds.",
                retry_delay,
            )
            await sleep(retry_delay)
            retry_delay = min(retry_delay * 2, 30)
        else:
            return
