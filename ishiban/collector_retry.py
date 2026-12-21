"""Bounded retry and pacing for one collector's storage writes and sweeps.

This module owns the collector's deterministic retry and pacing seams:

- bounded retries for lifecycle writes, observation ingestion, and catalogue
  and health writes, all wrapped through
  ``ishiban.storage.collector_boundary.storage_call``;
- the health outcome objects a refresh reports, so every health write names
  both its state and its summary at the call site;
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
import enum
import functools
import typing as typ

from ishiban import diagnostics, source_health
from ishiban.collector_enrichment import ENRICHMENT_WARNING
from ishiban.storage.collector_boundary import StorageUnavailableError, storage_call

CATALOGUE_INTERVAL_SECONDS = 300
LOGGER = diagnostics.get_logger("ishiban.collector")
LIVE_STATUS_SWEEP_INTERVAL_SECONDS = 90.0

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban import observation, session_reads
    from ishiban.live_background_probe import LiveBackgroundSweeper
    from ishiban.native_sweep_batch import NativePublisher
    from ishiban.observation_journal import SourceLifecycle


class ReconciliationOutcome(enum.Enum):
    """Distinguish an incomplete catalogue from partial GitHub enrichment."""

    COMPLETE = enum.auto()
    INCOMPLETE = enum.auto()
    ENRICHMENT_FAILED = enum.auto()


type RefreshResult = ReconciliationOutcome | typ.Literal["timeout", "unavailable"]


def catalogue_warning(outcome: RefreshResult) -> str | None:
    """Render a completed poll at the health reporting boundary.

    Returns
    -------
    str or None
        For example, successful publication clears a previous warning.
    """
    match outcome:
        case "timeout":
            return "Catalogue refresh timed out. Associations may be stale."
        case "unavailable":
            return "Catalogue refresh unavailable; associations may be stale."
        case ReconciliationOutcome.INCOMPLETE:
            return "Catalogue incomplete; associations may be stale."
        case ReconciliationOutcome.ENRICHMENT_FAILED:
            return ENRICHMENT_WARNING
        case ReconciliationOutcome.COMPLETE:
            return None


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


@dc.dataclass(slots=True)
class SourceHealth:
    """The health a source task reports, owned by one observer generation.

    The holder carries two independently stated facts:

    - ``state``, the lifecycle phase. It starts at ``catalogue_ready`` because
      the source tasks only exist after ``ready``, and ``promote`` moves it to
      ``following`` once initial reconciliation succeeds. A refresh retry
      therefore keeps reporting ``catalogue_ready`` until the catalogue write
      lands, exactly as ``RefreshLoop`` documents.
    - ``blocked``, an optional refusal that outranks the phase. While Lody has
      refused the observer there is no live stream, so every refresh must
      report ``disconnected`` with the refusal instead of the phase.

    Nothing here is inferred from task existence, and no coroutine reaches into
    another's attribute to choose a state: a source task calls :meth:`report`.

    >>> SourceHealth().report()
    HealthReport(state='catalogue_ready', summary=None)
    >>> SourceHealth(blocked="refused").report("stale").state
    'disconnected'
    """

    state: source_health.HealthState = "catalogue_ready"
    blocked: str | None = None

    @classmethod
    def blocked_by(cls, refusal: str) -> SourceHealth:
        """Return the health of a generation whose observer Lody refused.

        Returns
        -------
        SourceHealth
            A holder that reports ``disconnected`` with ``refusal``.
        """
        return cls(blocked=refusal)

    def publication_page(
        self, page: observation.CataloguePage
    ) -> observation.CataloguePage:
        """Preserve last-known associations while the observer is refused.

        Returns
        -------
        CataloguePage
            For example, a refused poll cannot remove absent sessions.
        """
        return page if self.blocked is None else dc.replace(page, complete=False)

    def promote(self) -> None:
        """Mark initial reconciliation as complete for this generation."""
        self.state = "following"

    def report(self, summary: str | None = None) -> source_health.HealthReport:
        """Return the health write a source task should publish.

        Returns
        -------
        source_health.HealthReport
            The refusal if there is one, otherwise the phase with ``summary``.
        """
        if self.blocked is not None:
            return source_health.HealthReport("disconnected", self.blocked)
        return source_health.HealthReport(self.state, summary)

    def completed_report(
        self, summary: str | None = None
    ) -> source_health.HealthReport:
        """Return the report a completed reconciliation publishes.

        This names ``following`` without promoting the holder, so the caller
        can write it first and promote only once the write is acknowledged. A
        refused generation still reports ``disconnected``.

        Returns
        -------
        source_health.HealthReport
            The refusal, or ``following`` with ``summary``.
        """
        if self.blocked is not None:
            return source_health.HealthReport("disconnected", self.blocked)
        return source_health.HealthReport("following", summary)


async def publish_health(
    store: SourceLifecycle, generation: int, report: source_health.HealthReport
) -> None:
    """Persist one fully stated health report through the storage boundary.

    For example, a completed refresh publishes ``following`` with its warning,
    while a refused generation publishes ``disconnected`` with the refusal.
    A retryable storage fault surfaces as ``StorageUnavailableError`` for the
    caller's retry owner to handle.
    """
    await storage_call(store.health(report.state, generation, report.summary))


def source_tasks(
    refresh: cabc.Coroutine[object, object, None],
    native: cabc.Coroutine[object, object, None],
) -> list[asyncio.Task[None]]:
    """Start the refresh and live-sweep tasks one observer generation owns.

    The caller keeps ownership: every returned task must be reaped with
    ``cancel_and_reap`` when the generation ends. Starting them only after
    ``ready`` is the collector's decision, not this helper's.

    Returns
    -------
    list[asyncio.Task[None]]
        The refresh task, then the live-sweep task.
    """
    return [asyncio.create_task(refresh), asyncio.create_task(native)]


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


async def record_source_loss(
    store: SourceLifecycle,
    generation: int,
    summary: str,
    sleep: cabc.Callable[[float], cabc.Awaitable[None]],
) -> None:
    """Persist the sanitized source-loss summary through bounded retries.

    For example, a storage retry reuses the same observer refusal.
    """
    await retry_lifecycle_write(
        "disconnected health",
        functools.partial(store.health, "disconnected", generation, summary),
        sleep,
    )


async def stop_if_confirmed(
    store: SourceLifecycle,
    generation: int,
    *,
    has_confirmed_generation: bool,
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
    """Own one collector's store and pacing callbacks for periodic refresh.

    ``health`` is the generation's ``SourceHealth`` holder, and it is the only
    thing that selects a health state. ``run`` promotes it to ``following``
    after the first successful refresh, so a failed or retried initial pass
    keeps the quiet ``catalogue_ready`` state.

    For example, ``RefreshLoop(store, generation, refresh, sleep).run(initial)``
    retains ``initial`` until a refresh succeeds.
    """

    store: SourceLifecycle
    generation: int
    refresh_once: cabc.Callable[
        [observation.CataloguePage | None], cabc.Awaitable[None]
    ]
    sleep: cabc.Callable[[float], cabc.Awaitable[None]]
    health: SourceHealth = dc.field(default_factory=SourceHealth)

    async def run(
        self, initial: observation.CataloguePage | None, *, start_immediately: bool
    ) -> None:
        """Retry storage faults with capped backoff and periodic pacing.

        For example, an immediate initial refresh runs before the first sleep.
        ``refresh_once`` promotes ``health`` itself once its reconciliation
        succeeds, so this loop owns only retry pacing.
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
                await self._publish_failure(retry_delay=retry_delay, attempt=attempt)
                await self.sleep(retry_delay)
                retry_delay = min(retry_delay * 2, 30)
            else:
                initial = None
                retry_delay = 1.0
                attempt = 0
                await self.sleep(CATALOGUE_INTERVAL_SECONDS)

    async def _publish_failure(self, *, retry_delay: float, attempt: int) -> None:
        """Publish a catalogue fault without changing retry ownership.

        For example, an initial refresh reports ``catalogue_ready`` until its
        catalogue write succeeds, because the holder is only promoted then.
        """
        LOGGER.warning(
            f"Catalogue storage unavailable; retrying in {retry_delay} "
            f"seconds attempt={attempt}."
        )
        report = self.health.report("Catalogue storage unavailable; retrying.")
        try:
            await storage_call(
                self.store.health(report.state, self.generation, report.summary)
            )
        except StorageUnavailableError:
            LOGGER.warning("Catalogue storage warning could not be persisted.")
