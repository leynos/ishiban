"""Schedule bounded collector sweeps for unknown activity and family recency.

``ishiban.collector`` owns this loop and the shared Lody semaphore. Candidate
selection lives in ``ishiban.enrichment_candidates`` and its paging adapter;
this module translates catalogue rows into domain ``CatalogueFacts``, owns
per-sweep rotation offsets and passes explicit pages and reader ports to
``ishiban.enrichment_sweep.EnrichmentSweepExecutor``. The sweep executor owns
guarded commits, idle reconciliation and bounded workers.

``CollectorEnricher.run_forever`` opens the requested reader ports once through
``ishiban.enrichment_readers.opened_reader_ports`` when it owns their lifetime,
and passes the resolved ports to each periodic sweep. The ``make_lody_semaphore``
budget is shared with other collector readers.
"""

import asyncio
import dataclasses as dc
import functools
import typing as typ

from sqlalchemy.exc import OperationalError

from ishiban import diagnostics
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
from ishiban.session_status import read_confirmed_idle_status

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban import protocol, storage
    from ishiban.domain import CatalogueFacts
    from ishiban.stale_active_reconciler import IdleStatusReader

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
        self._selector = EnrichmentCandidatePager(self.store)

    def note_catalogue(self, sessions: cabc.Sequence[protocol.RawSession]) -> None:
        """Translate catalogue rows to domain facts and wake periodic enrichment."""
        self._catalogue_sessions = catalogue_facts(sessions)
        self._has_catalogue.set()

    def _executor(self, *, recency_start: int) -> EnrichmentSweepExecutor:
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
            )
        )

    async def enrich_once(
        self,
        generation: int,
        *,
        readers: EnrichmentReaderPorts,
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
        self._activity_offset = page.next_activity_offset
        self._recency_offset = page.next_recency_offset
        return await self._executor(recency_start=recency_start).run_sweep(
            SweepRequest(
                generation=generation,
                activity_candidates=page.activity_candidates,
                recency_candidates=page.recency_candidates,
                readers=readers,
            )
        )

    async def run_forever(
        self,
        generation_supplier: cabc.Callable[[], int],
        *,
        readers: EnrichmentReaderPorts,
    ) -> None:
        """Run periodic unknown-activity and family-recency sweeps until cancelled.

        When ``readers`` requests executor-owned ports, the pair is opened once
        for the loop lifetime and closed when the loop exits or is cancelled.
        """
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
        ) as source:
            await self._has_catalogue.wait()
            await self._run_sweeps(generation_supplier, source)

    async def _run_sweeps(
        self,
        generation_supplier: cabc.Callable[[], int],
        readers: EnrichmentReaderPorts,
    ) -> None:
        """Run periodic sweeps with one resolved reader source until cancelled."""
        while True:
            try:
                await self.enrich_once(generation_supplier(), readers=readers)
            except OperationalError:
                LOGGER.warning(
                    "Collector enrichment storage unavailable; retrying later."
                )
            await asyncio.sleep(ENRICHMENT_SWEEP_INTERVAL_SECONDS)
