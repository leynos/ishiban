"""Keep the chronology current across observer reconnects.

``cli.collect_workspace`` enters ``log_worker`` once for each workspace. An
index failure is logged and retried without disturbing observation.
"""

import asyncio
import contextlib
import typing as typ

import msgspec
from sqlalchemy.exc import SQLAlchemyError

from ishiban import diagnostics
from ishiban.task_ownership import cancel_and_reap, observed_task

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.event_log import LogIndexer

_LOGGER = diagnostics.get_logger("ishiban.collector_log")


async def _run(mirror: LogIndexer) -> None:
    """Drain backfill immediately and retry failed batches from committed state."""
    while True:
        try:
            pending = await mirror.collect_batch()
        except SQLAlchemyError, msgspec.DecodeError, OSError:
            _LOGGER.warning("Event log indexing unavailable. Retrying in 10 seconds.")
            await asyncio.sleep(10)
        else:
            await asyncio.sleep(0 if pending else 1)


@contextlib.asynccontextmanager
async def log_worker(mirror: LogIndexer) -> cabc.AsyncIterator[None]:
    """Own the index task, for example across every source reconnect.

    Yields
    ------
    None
        The collector lifetime before database disposal.
    """
    task = observed_task(_run(mirror), "event_log")
    try:
        yield
    finally:
        await cancel_and_reap((task,))
