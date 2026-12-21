"""Schedule bounded collector sweeps for unknown activity and family recency.

``ishiban.collector`` owns this loop and the shared Lody semaphore. Candidate
selection lives in ``ishiban.enrichment_candidates`` and its paging adapter;
this module translates catalogue rows into domain ``CatalogueFacts``, owns
per-sweep rotation offsets and passes explicit pages and reader ports to
``ishiban.enrichment_sweep.EnrichmentSweepExecutor``. The sweep executor owns
guarded commits, idle reconciliation and bounded workers.

``CollectorEnricher.run_forever`` waits for the first catalogue, opens the
requested reader ports once through
``ishiban.enrichment_readers.opened_reader_ports`` when it owns their lifetime,
and passes the resolved ports to each periodic sweep. ``EnrichmentScheduler``
owns the interval and retries transient ``StorageUnavailableError`` faults from
the collector storage boundary. ``CollectorEnricher`` advances rotation offsets
only after the selected sweep completes, so a failed sweep retries the same
page. The ``make_lody_semaphore`` budget is shared with other collector readers.
"""

import asyncio
import dataclasses as dc
import functools
import typing as typ

from ishiban import diagnostics
from ishiban.collector_retry import RetryingSweep
from ishiban.enrichment_readers import (
    EnrichmentReaderPorts,
    create_owned_readers,
    opened_reader_ports,
)
from ishiban.enrichment_selection import (
    EnrichmentCandidatePager,
    catalogue_facts,
)
from ishiban.enrichment_sweep import (
    EnrichmentCounts,
    EnrichmentSweepExecutor,
    SweepInputs,
    SweepRequest,
)
from ishiban.live_background_probe import epoch_ms
from ishiban.session_registry import LEGACY_PROVIDER
from ishiban.session_status import read_confirmed_idle_status
from ishiban.storage.collector_boundary import StorageUnavailableError

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban import observation, storage
    from ishiban.domain import CatalogueFacts, IdleStatusReader
    from ishiban.session_reads import GenerationReads, SessionReads

LOGGER = diagnostics.get_logger("ishiban.activity_enrichment")

COLLECTOR_LODY_CONCURRENCY = 4
ENRICHMENT_SWEEP_INTERVAL_SECONDS = 60.0


def make_lody_semaphore() -> asyncio.Semaphore:
    """Create the collector's shared Lody subprocess concurrency semaphore.

    Returns
    -------
    asyncio.Semaphore
        Shared semaphore capping concurrent enrichment CLI children.
    """
    return asyncio.Semaphore(COLLECTOR_LODY_CONCURRENCY)


@dc.dataclass(eq=False, repr=False)
class CollectorEnricher:
    """Own rotation state and the periodic collector enrichment schedule."""

    store: storage.Store
    workspace: str
    executable: str = "lody"
    clock_ms: cabc.Callable[[], int] = dc.field(default=epoch_ms, kw_only=True)
    idle_status_reader: IdleStatusReader | None = dc.field(default=None, kw_only=True)
    semaphore: asyncio.Semaphore = dc.field(
        default_factory=make_lody_semaphore, kw_only=True
    )
    owner_reads: SessionReads | None = dc.field(default=None, kw_only=True)
    has_legacy_activity: bool = dc.field(default=True, kw_only=True)
    sweep_sleep: cabc.Callable[[float], cabc.Awaitable[None]] = dc.field(
        default=asyncio.sleep, kw_only=True
    )

    def __post_init__(self) -> None:
        """Bind store, workspace selector, CLI executable, and clock."""
        self._idle_reader: IdleStatusReader = (
            self.idle_status_reader
            or functools.partial(
                read_confirmed_idle_status,
                self.workspace,
                executable=self.executable,
                semaphore=self.semaphore,
            )
        )
        self._catalogue_sessions: tuple[CatalogueFacts, ...] = ()
        self._has_catalogue = asyncio.Event()
        self._activity_offset = 0
        self._recency_offset = 0
        providers = self.owner_reads.providers if self.owner_reads else {}
        activity = {
            instance
            for (instance, _), ports in providers.items()
            if ports.activity is not None and instance != LEGACY_PROVIDER
        }
        if self.has_legacy_activity:
            activity.add(LEGACY_PROVIDER)
        self._selector = EnrichmentCandidatePager(self.store, frozenset(activity))

    def replace_catalogue(
        self, sessions: cabc.Sequence[observation.DiscoveredSession]
    ) -> None:
        """Replace sweep membership and signal readiness, even for an empty page."""
        self._catalogue_sessions = catalogue_facts(sessions)
        self._has_catalogue.set()

    def note_partial_catalogue(
        self, sessions: cabc.Sequence[observation.DiscoveredSession]
    ) -> None:
        """Refresh known facts without waking enrichment or adding new members.

        For example, the committed prefix of an interrupted publication can
        update a session's message time while retaining all omitted sessions.
        """
        self._catalogue_sessions = catalogue_facts(
            sessions, prior=self._catalogue_sessions
        )

    def _executor(
        self, *, recency_start: int, scope: GenerationReads | None
    ) -> EnrichmentSweepExecutor:
        """Bind the current catalogue and recency rotation offset to an executor.

        Returns
        -------
        EnrichmentSweepExecutor
            Sweep owner for the current catalogue page and reader budget.
        """
        return EnrichmentSweepExecutor(
            SweepInputs(
                store=self.store,
                workspace=self.workspace,
                executable=self.executable,
                clock_ms=self.clock_ms,
                semaphore=self.semaphore,
                idle_status_reader=self._idle_reader,
                catalogue_sessions=self._catalogue_sessions,
                recency_start=recency_start,
            ),
            owner_reads=scope.reads if scope else self.owner_reads,
        )

    async def enrich_once(
        self,
        generation: int,
        *,
        readers: EnrichmentReaderPorts,
        scope: GenerationReads | None = None,
    ) -> EnrichmentCounts:
        """Run one bounded unknown-activity and family-recency sweep.

        Returns
        -------
        EnrichmentCounts
            Counts of quiet activity and recency projections committed.
        """
        activity_start = self._activity_offset
        recency_start = self._recency_offset
        page = await self._selector.page(
            self._catalogue_sessions,
            activity_start=activity_start,
            recency_start=recency_start,
        )
        if not page.activity_candidates and not page.recency_candidates:
            return EnrichmentCounts(0, 0)
        counts = await self._executor(
            recency_start=recency_start, scope=scope
        ).run_sweep(
            SweepRequest(
                generation=generation,
                activity_candidates=page.activity_candidates,
                recency_candidates=page.recency_candidates,
                readers=readers,
            )
        )
        # Retry the same page after a failed sweep; rotate only completed work.
        self._activity_offset = page.next_activity_offset
        self._recency_offset = page.next_recency_offset
        return counts

    async def run_forever(
        self,
        generation_supplier: cabc.Callable[[], int],
        *,
        readers: EnrichmentReaderPorts,
        scope: GenerationReads | None = None,
    ) -> None:
        """Run periodic unknown-activity and family-recency sweeps until cancelled.

        When ``readers`` requests executor-owned ports, the pair is opened once
        for the loop lifetime and closed when the loop exits or is cancelled.
        """
        await self._has_catalogue.wait()
        create_readers = functools.partial(
            create_owned_readers,
            self.store.workspace_id,
            self.workspace,
            self.executable,
            semaphore=self.semaphore,
        )
        async with opened_reader_ports(
            readers,
            create_owned=create_readers,
            group=scope.group if scope else None,
        ) as source:
            scheduler = EnrichmentScheduler(
                lambda: self.enrich_once(
                    generation_supplier(), readers=source, scope=scope
                ),
                self.sweep_sleep,
            )
            await scheduler.run()


@dc.dataclass(frozen=True, slots=True)
class EnrichmentScheduler:
    """Run bounded collector enrichment sweeps at a fixed interval.

    A retryable store fault arrives at this scheduler as
    ``StorageUnavailableError`` from the collector storage boundary.
    """

    sweep: cabc.Callable[[], cabc.Awaitable[EnrichmentCounts]]
    sleep: cabc.Callable[[float], cabc.Awaitable[None]]
    interval_seconds: float = ENRICHMENT_SWEEP_INTERVAL_SECONDS

    async def run(self) -> None:
        """Retry transient ``StorageUnavailableError`` faults until cancelled.

        For example, one unavailable snapshot logs a fixed warning and waits
        for the next interval before trying the same enrichment page again.
        """
        await RetryingSweep(
            self.sweep,
            self.sleep,
            interval_seconds=self.interval_seconds,
            retry_exception=StorageUnavailableError,
            logger=LOGGER,
            retry_warning="Collector enrichment storage unavailable; retrying later.",
        ).run()
