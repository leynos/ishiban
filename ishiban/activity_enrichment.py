"""Enrich unknown activity on request and family recency on a schedule.

``ishiban.collector`` owns this service and the shared Lody semaphore.
``enrich_session`` reads the one unknown session that ``ishiban.quiet_polls``
chose. ``run_forever`` waits for the first catalogue and then sweeps bounded
pages of family members whose recency is missing or stale. Candidate selection
lives in ``ishiban.enrichment_candidates`` and its paging adapter;
``ishiban.enrichment_sweep.EnrichmentSweepExecutor`` owns the guarded commits,
idle reconciliation and bounded workers.

Each caller opens its reader ports once for its own lifetime through
``opened_readers``. ``EnrichmentScheduler`` owns the interval and retries
transient ``StorageUnavailableError`` faults from the collector storage
boundary. The rotation offset advances only after the selected sweep completes,
so a failed sweep retries the same page.
"""

import asyncio
import dataclasses as dc
import functools
import typing as typ

from ishiban import diagnostics
from ishiban.collector_retry import RetryingSweep
from ishiban.enrichment_candidates import unknown_activity_candidate
from ishiban.enrichment_readers import (
    EnrichmentReaderPorts,
    create_owned_readers,
    opened_reader_ports,
)
from ishiban.enrichment_selection import catalogue_facts, recency_page
from ishiban.enrichment_sweep import EnrichmentSweepExecutor, SweepInputs
from ishiban.live_background_probe import epoch_ms
from ishiban.quiet_queue import PollOutcome
from ishiban.session_read_ports import COLLECTOR_LODY_CONCURRENCY
from ishiban.session_status import read_confirmed_idle_status
from ishiban.storage.collector_boundary import StorageUnavailableError, storage_call
from ishiban.storage.enrichment_projections import typed_enrichment_projections

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import contextlib

    from ishiban import observation, storage
    from ishiban.domain import CatalogueFacts, IdleStatusReader
    from ishiban.enrichment_readers import SweepReaderSource
    from ishiban.session_reads import GenerationReads, SessionReads

LOGGER = diagnostics.get_logger("ishiban.activity_enrichment")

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
    """Own catalogue facts, recency rotation and the enrichment schedule."""

    store: storage.Store
    workspace: str
    executable: str = "lody"
    clock_ms: cabc.Callable[[], int] = dc.field(default=epoch_ms, kw_only=True)
    idle_status_reader: IdleStatusReader | None = dc.field(default=None, kw_only=True)
    semaphore: asyncio.Semaphore = dc.field(
        default_factory=make_lody_semaphore, kw_only=True
    )
    owner_reads: SessionReads | None = dc.field(default=None, kw_only=True)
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
        self._recency_offset = 0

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
        self,
        generation: int,
        readers: SweepReaderSource,
        scope: GenerationReads | None,
    ) -> EnrichmentSweepExecutor:
        """Bind one generation's readers to an executor.

        Returns
        -------
        EnrichmentSweepExecutor
            Owner of the guarded reads and commits.
        """
        return EnrichmentSweepExecutor(
            SweepInputs(
                store=self.store,
                clock_ms=self.clock_ms,
                idle_status_reader=self._idle_reader,
                generation=generation,
                readers=readers,
            ),
            owner_reads=scope.reads if scope else self.owner_reads,
        )

    def opened_readers(
        self,
        readers: EnrichmentReaderPorts,
        scope: GenerationReads | None = None,
        *,
        semaphore: asyncio.Semaphore | None = None,
    ) -> contextlib.AbstractAsyncContextManager[SweepReaderSource]:
        """Open the requested ports for one caller's lifetime.

        ``semaphore`` replaces the shared permits, for example with the
        guarded ones that the quiet-session queue needs.

        Returns
        -------
        contextlib.AbstractAsyncContextManager
            Injected ports unchanged, or a new pair that closes on exit.
        """
        create = functools.partial(
            create_owned_readers,
            self.store.workspace_id,
            self.workspace,
            self.executable,
            semaphore=semaphore or self.semaphore,
        )
        return opened_reader_ports(
            readers, create_owned=create, group=scope.group if scope else None
        )

    async def enrich_session(
        self,
        session_id: str,
        generation: int,
        *,
        readers: SweepReaderSource,
        scope: GenerationReads | None = None,
    ) -> PollOutcome:
        """Read one session's activity if it is still unknown.

        Returns
        -------
        PollOutcome
            ``UNCHANGED`` when the observer resolved the session first.
        """
        row = await storage_call(self.store.session_projection(session_id))
        projections = typed_enrichment_projections([] if row is None else [row])
        facts = {fact.session_id: fact for fact in self._catalogue_sessions}
        for projection in projections:
            candidate = unknown_activity_candidate(projection, facts.get(session_id))
            if candidate is not None:
                executor = self._executor(generation, readers, scope)
                return await executor.enrich_activity(candidate)
        return PollOutcome.UNCHANGED

    async def enrich_once(
        self,
        generation: int,
        *,
        readers: SweepReaderSource,
        scope: GenerationReads | None = None,
    ) -> int:
        """Run one bounded family-recency sweep.

        Returns
        -------
        int
            Count of quiet recency projections committed.
        """
        page = await recency_page(
            self.store, self._catalogue_sessions, start_at=self._recency_offset
        )
        if not page.candidates:
            return 0
        committed = await self._executor(generation, readers, scope).run_recency(
            page.candidates
        )
        # Retry the same page after a failed sweep; rotate only completed work.
        self._recency_offset = page.next_offset
        return committed

    async def run_forever(
        self,
        generation_supplier: cabc.Callable[[], int],
        *,
        readers: EnrichmentReaderPorts,
        scope: GenerationReads | None = None,
    ) -> None:
        """Run periodic family-recency sweeps until cancelled.

        When ``readers`` requests executor-owned ports, the pair is opened once
        for the loop lifetime and closed when the loop exits or is cancelled.
        """
        await self._has_catalogue.wait()
        async with self.opened_readers(readers, scope) as source:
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

    sweep: cabc.Callable[[], cabc.Awaitable[int]]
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
