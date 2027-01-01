"""Keep the chronology current across observer reconnects.

``cli.collect_workspace`` enters ``log_worker`` once for each workspace. An
index failure is logged and retried without disturbing observation. The
records carry only fixed labels, an error class, journal IDs and counts.
"""

import asyncio
import contextlib
import dataclasses as dc
import typing as typ

from ishiban import diagnostics
from ishiban.event_log import LogIndexError
from ishiban.task_ownership import cancel_and_reap, observed_task

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.event_log import LogIndexer

_LOGGER = diagnostics.get_logger("ishiban.collector_log")


@dc.dataclass(frozen=True, slots=True)
class LogPacing:
    """Seconds to wait after a failed batch and between checks when current."""

    retry: float = 10.0
    idle: float = 1.0


@dc.dataclass(slots=True)
class _Tally:
    """Count batches and failures over one worker lifetime."""

    batches: int = 0
    failures: int = 0
    attempt: int = 0
    is_caught_up: bool = False

    def failed(self, error: LogIndexError, retry: float) -> None:
        """Report where indexing stopped and why."""
        self.failures += 1
        self.attempt += 1
        cause = error.__cause__
        category = (
            diagnostics.source_failure_category(cause)
            if isinstance(cause, Exception)
            else "Exception"
        )
        _LOGGER.warning(
            "operation=event_log.index outcome=unavailable "
            f"error_class={category} after={error.after} "
            f"journal_id={error.journal_id} attempt={self.attempt} "
            f"failures={self.failures} retry_seconds={retry:g}"
        )

    def succeeded(self, mirror: LogIndexer, *, pending: bool) -> None:
        """Report a recovery and the end of the first backfill, once each."""
        self.batches += 1
        outcomes = ["recovered"] if self.attempt else []
        if not (pending or self.is_caught_up):
            self.is_caught_up = True
            outcomes.append("caught_up")
        self.attempt = 0
        for outcome in outcomes:
            _LOGGER.info(
                f"operation=event_log.index outcome={outcome} "
                f"indexed_through={mirror.indexed_through} "
                f"batches={self.batches} failures={self.failures}"
            )


async def _run(mirror: LogIndexer, pacing: LogPacing) -> None:
    """Drain backfill immediately and retry failed batches from committed state."""
    tally = _Tally()
    while True:
        try:
            pending = await mirror.collect_batch()
        except LogIndexError as error:
            tally.failed(error, pacing.retry)
            await asyncio.sleep(pacing.retry)
        else:
            tally.succeeded(mirror, pending=pending)
            await asyncio.sleep(0 if pending else pacing.idle)


@contextlib.asynccontextmanager
async def log_worker(
    mirror: LogIndexer, pacing: LogPacing | None = None
) -> cabc.AsyncIterator[None]:
    """Own the index task, for example across every source reconnect.

    Yields
    ------
    None
        The collector lifetime before database disposal.
    """
    task = observed_task(_run(mirror, pacing or LogPacing()), "event_log")
    try:
        yield
    finally:
        await cancel_and_reap((task,))
