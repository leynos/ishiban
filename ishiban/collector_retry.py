"""Bounded retry and pacing for one collector's storage writes and sweeps.

This module owns the collector's deterministic retry and pacing seams:

- bounded retries for lifecycle writes, observation ingestion, and catalogue
  and health writes, all wrapped through
  ``ishiban.storage.collector_boundary.storage_call``;
- the 90-second native live-status sweep cadence in ``run_live_sweeps`` and
  ``LIVE_STATUS_SWEEP_INTERVAL_SECONDS``;
- periodic catalogue refresh pacing and retry through ``RefreshLoop``.

``ishiban.collector`` supervises these operations and owns reconciliation.
``ishiban.live_background_probe`` supplies the sweeper behaviour that
``run_live_sweeps`` paces. Retry delays and sweep intervals are injected so
tests can drive them without wall-clock waits.

For example, ``retry_lifecycle_write`` waits for SQLite to recover before a
generation or health write advances the collector.
"""

import asyncio
import dataclasses as dc
import functools
import typing as typ

from ishiban import diagnostics
from ishiban.protocol import Catalogue, ProtocolError
from ishiban.storage.collector_boundary import StorageUnavailableError, storage_call
from ishiban.task_ownership import cancel_and_reap

LOGGER = diagnostics.get_logger("ishiban.collector")
LIVE_STATUS_SWEEP_INTERVAL_SECONDS = 90.0

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.domain import CatalogueEntry, Envelope
    from ishiban.live_background_probe import LiveBackgroundSweeper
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


async def record_source_loss(
    store: Store,
    generation: int,
    error: Exception,
    sleep: cabc.Callable[[float], cabc.Awaitable[None]],
) -> None:
    """Persist disconnected health that names the source failure.

    For example, an observer exit records its protocol message, while an
    ``OSError`` records only its type, so no host detail reaches health.
    """
    summary = f"Lody source failure ({type(error).__name__}); reconnecting."
    if isinstance(error, ProtocolError):
        summary = str(error)
    await retry_lifecycle_write(
        "disconnected health",
        functools.partial(store.health, "disconnected", generation, summary),
        sleep,
    )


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
        await storage_call(store.health("stopped", generation))
    except StorageUnavailableError:
        LOGGER.warning("Collector stopped health could not be persisted.")


async def run_live_sweeps(
    sweeper: LiveBackgroundSweeper,
    persist_entry: cabc.Callable[[CatalogueEntry], cabc.Awaitable[object]],
    *,
    sleep: cabc.Callable[[float], cabc.Awaitable[None]] = asyncio.sleep,
) -> None:
    """Retry native sweep storage faults on the collector's periodic cadence."""
    await sweeper.wait_for_catalogue()
    while True:
        try:
            await sweeper.sweep_once(persist_entry)
        except StorageUnavailableError:
            LOGGER.warning("Live background sweep storage unavailable; retrying later.")
        await sleep(LIVE_STATUS_SWEEP_INTERVAL_SECONDS)


async def ingest_with_retry(
    store: Store,
    record: tuple[Envelope, bytes],
    *,
    generation: int,
    sleep: cabc.Callable[[float], cabc.Awaitable[None]],
) -> None:
    """Retain one decoded observer record until its commit is acknowledged.

    For example, a lost acknowledgement repeats the same stream identity and
    sequence. Journal deduplication preserves one committed event.
    """
    event, line = record
    retry_delay = 1.0
    attempt = 0
    while True:
        try:
            await storage_call(store.ingest(event, generation, raw=line))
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


@dc.dataclass(frozen=True, slots=True)
class RefreshLoop:
    """Own one collector's store and pacing callbacks for periodic refresh.

    For example, ``RefreshLoop(store, generation, refresh, sleep).run(initial)``
    retains ``initial`` until a refresh succeeds.
    """

    store: Store
    generation: int
    refresh_once: cabc.Callable[[Catalogue | None], cabc.Awaitable[None]]
    sleep: cabc.Callable[[float], cabc.Awaitable[None]]
    disconnected: bool = False

    async def run(self, initial: Catalogue | None, *, start_immediately: bool) -> None:
        """Retry storage faults with capped backoff and periodic pacing.

        For example, an immediate initial refresh runs before the first sleep.
        """
        interval = 30 if self.disconnected else 300
        is_initial = start_immediately
        retry_delay = 1.0
        attempt = 0
        if not start_immediately:
            await self.sleep(interval)
        while True:
            try:
                await self.refresh_once(initial)
            except StorageUnavailableError:
                attempt += 1
                await self._publish_failure(
                    is_initial=is_initial, retry_delay=retry_delay, attempt=attempt
                )
                await self.sleep(retry_delay)
                retry_delay = min(retry_delay * 2, 30)
            else:
                initial = None
                is_initial = False
                retry_delay = 1.0
                attempt = 0
                await self.sleep(interval)

    async def _publish_failure(
        self, *, is_initial: bool, retry_delay: float, attempt: int
    ) -> None:
        """Publish a catalogue fault without changing retry ownership.

        For example, an initial refresh reports ``catalogue_ready`` until its
        catalogue write succeeds.
        """
        LOGGER.warning(
            f"Catalogue storage unavailable; retrying in {retry_delay} "
            f"seconds attempt={attempt}."
        )
        if self.disconnected:
            # The observer refusal remains the owning health diagnostic.
            return
        try:
            await storage_call(
                self.store.health(
                    "catalogue_ready" if is_initial else "following",
                    self.generation,
                    "Catalogue storage unavailable; retrying.",
                )
            )
        except StorageUnavailableError:
            LOGGER.warning("Catalogue storage warning could not be persisted.")


POLLING_NOTICE = "Polling catalogue and targeted activity. Live observer disabled."


async def run_polling(
    store: Store,
    generation: int,
    start: cabc.Callable[[], list[asyncio.Task[None]]],
    sleep: cabc.Callable[[float], cabc.Awaitable[None]],
) -> None:
    """Supervise the fallback readers without opening a workspace observer.

    For example, a polling collector must record disconnected health before
    its first sweep so same-generation evidence can be reconciled.
    """
    await retry_lifecycle_write(
        "disconnected health",
        functools.partial(store.health, "disconnected", generation, POLLING_NOTICE),
        sleep,
    )
    tasks = start()
    try:
        await asyncio.gather(*tasks)
    finally:
        await cancel_and_reap(tasks)
