"""Retry transient collector faults and pace refreshes and live sweeps.

Callers supply operations, sleep hooks and the refresh failure callback.
Only storage unavailability triggers backoff in the collector loops. A
RetryingSweep names its own transient exception. Cancellation and unrelated
errors propagate to the owner.
"""

import asyncio
import dataclasses as dc
import typing as typ

from ishiban import diagnostics
from ishiban.storage.collector_boundary import StorageUnavailableError, storage_call

CATALOGUE_INTERVAL_SECONDS = 300
LOGGER = diagnostics.get_logger("ishiban.collector")
LIVE_STATUS_SWEEP_INTERVAL_SECONDS = 90.0

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban import observation, session_reads
    from ishiban.live_background_probe import LiveBackgroundSweeper
    from ishiban.native_sweep_batch import NativePublisher


@dc.dataclass(frozen=True, slots=True)
class RetryingSweep:
    """Run one sweep repeatedly, retrying only its named transient fault.

    For example, a storage outage logs the caller's fixed warning and waits
    for the next interval before retrying the same page. Other exceptions
    propagate to the owning task's failure observer.
    """

    sweep: cabc.Callable[[], cabc.Awaitable[object]]
    sleep: cabc.Callable[[float], cabc.Awaitable[None]]
    interval_seconds: float
    retry_exception: type[BaseException]
    logger: diagnostics.LoggerSink
    retry_warning: str

    async def run(self) -> None:
        """Loop until cancellation, retrying only the configured fault."""
        while True:
            try:
                await self.sweep()
            except self.retry_exception:
                self.logger.warning(self.retry_warning)
            await self.sleep(self.interval_seconds)


async def retry_lifecycle_write[Result](
    operation: typ.Literal["generation", "disconnected health", "checkpoint"],
    write: cabc.Callable[[], cabc.Awaitable[Result]],
    sleep: cabc.Callable[[float], cabc.Awaitable[None]],
) -> Result:
    """Retry a generation, checkpoint read or disconnect before advancing.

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
                f"Collector {operation} storage unavailable; retrying in "
                f"{retry_delay} seconds attempt={attempt}."
            )
            await sleep(retry_delay)
            retry_delay = min(retry_delay * 2, 30)


async def run_live_sweeps(
    sweeper: LiveBackgroundSweeper,
    persist_entry: NativePublisher,
    *,
    sleep: cabc.Callable[[float], cabc.Awaitable[None]] = asyncio.sleep,
    scope: session_reads.GenerationReads | None = None,
) -> None:
    """Retry native sweep storage faults on the collector's periodic cadence."""
    await sweeper.wait_for_catalogue()
    while True:
        try:
            await sweeper.sweep_once(
                persist_entry, owner_reads=scope.reads if scope else None
            )
        except StorageUnavailableError:
            LOGGER.warning("Live background sweep storage unavailable; retrying later.")
        await sleep(LIVE_STATUS_SWEEP_INTERVAL_SECONDS)


async def ingest_with_retry(
    write: cabc.Callable[[], cabc.Awaitable[int]],
    sleep: cabc.Callable[[float], cabc.Awaitable[None]],
) -> None:
    """Retry the caller's prepared write until storage acknowledges it.

    For example, a lost acknowledgement repeats the same operation before
    the collector consumes another record. The caller owns wire provenance.
    """
    retry_delay = 1.0
    attempt = 0
    while True:
        try:
            await storage_call(write())
        except StorageUnavailableError:
            attempt += 1
            LOGGER.warning(
                f"Observer storage unavailable; retrying in {retry_delay} "
                f"seconds attempt={attempt}."
            )
            await sleep(retry_delay)
            retry_delay = min(retry_delay * 2, 30)
        else:
            return


@dc.dataclass(slots=True)
class RefreshLoop:
    """Pace periodic refreshes and retry a failed page with bounded backoff.

    For example, an immediate first pass retains the supplied catalogue
    until the refresh callback acknowledges it. The caller owns publication.
    """

    refresh_once: cabc.Callable[
        [observation.CataloguePage | None], cabc.Awaitable[None]
    ]
    sleep: cabc.Callable[[float], cabc.Awaitable[None]]
    publish_failure: cabc.Callable[[], cabc.Awaitable[None]]

    async def run(
        self, initial: observation.CataloguePage | None, *, start_immediately: bool
    ) -> None:
        """Retry storage faults with capped backoff and periodic pacing.

        For example, an immediate initial refresh runs before the first sleep.
        Only a successful pass discards the initial page and resets backoff.
        """
        retry_delay = 1.0
        attempt = 0
        if not start_immediately:
            await self.sleep(CATALOGUE_INTERVAL_SECONDS)
        while True:
            try:
                await self.refresh_once(initial)
            except StorageUnavailableError:
                attempt += 1
                LOGGER.warning(
                    f"Catalogue storage unavailable; retrying in {retry_delay} "
                    f"seconds attempt={attempt}."
                )
                await self.publish_failure()
                await self.sleep(retry_delay)
                retry_delay = min(retry_delay * 2, 30)
            else:
                initial = None
                retry_delay = 1.0
                attempt = 0
                await self.sleep(CATALOGUE_INTERVAL_SECONDS)
