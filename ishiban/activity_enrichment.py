"""Schedule bounded collector sweeps for unknown activity and family recency.

``ishiban.collector`` owns this loop and the shared Lody semaphore. Candidate
selection lives in ``ishiban.enrichment_candidates`` and its paging adapter.
Guarded commits use ``ishiban.storage.enrichment_writer``. The
``make_lody_semaphore`` budget is shared with other collector readers.
``CollectorEnricher.run_forever`` schedules sweeps whose ``EnrichmentCounts``
record quiet commits.
"""

import asyncio
import dataclasses as dc
import functools
import logging
import typing as typ

from sqlalchemy.exc import OperationalError

from ishiban.enrichment_candidates import MAX_RECENCY_PROBES
from ishiban.enrichment_selection import EnrichmentCandidatePager
from ishiban.enrichment_sweep import (
    ActivityReader,
    EnrichmentCounts,
    EnrichmentSweepExecutor,
    ShowReader,
    ShowReadPort,
    SweepInputs,
    SweepRequest,
)
from ishiban.live_background_probe import epoch_ms
from ishiban.session_status import read_confirmed_idle_status

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban import enrichment_readers, protocol, stale_active_reconciler, storage

LOGGER = logging.getLogger(__name__)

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


class EnrichmentReaderOptions(typ.TypedDict, total=False):
    """Optional readers sharing the production evidence-bearing signatures."""

    read_activity: ActivityReader
    read_show: ShowReader
    read_idle_status: stale_active_reconciler.IdleStatusReader
    _owned_readers: enrichment_readers.OwnedReaders
    _show_port: ShowReadPort


@dc.dataclass(eq=False, repr=False)
class CollectorEnricher:
    """Coordinate bounded unknown-activity and family-recency sweeps."""

    store: storage.Store
    workspace: str
    executable: str = "lody"
    clock_ms: cabc.Callable[[], int] = dc.field(default=epoch_ms, kw_only=True)
    idle_status_reader: stale_active_reconciler.IdleStatusReader | None = dc.field(
        default=None, kw_only=True
    )
    semaphore: asyncio.Semaphore = dc.field(
        default_factory=make_lody_semaphore, kw_only=True
    )

    def __post_init__(self) -> None:
        """Bind store, workspace selector, CLI executable, and clock."""
        self._idle_reader: stale_active_reconciler.IdleStatusReader = (
            self.idle_status_reader
            or functools.partial(
                read_confirmed_idle_status,
                self.workspace,
                executable=self.executable,
                semaphore=self.semaphore,
            )
        )
        self._catalogue_sessions: tuple[protocol.RawSession, ...] = ()
        self._has_catalogue = asyncio.Event()
        self._selector = EnrichmentCandidatePager(self.store)

    def note_catalogue(self, sessions: cabc.Sequence[protocol.RawSession]) -> None:
        """Record the latest catalogue rows and wake periodic enrichment."""
        self._catalogue_sessions = tuple(sessions)
        self._has_catalogue.set()

    def _new_readers(
        self,
    ) -> enrichment_readers.OwnedReaders:
        """Build owned readers with the collector's shared Lody semaphore.

        Returns
        -------
        OwnedReaders
            Activity and session-show readers for one generation lifecycle.
        """
        return self._executor()._new_readers()

    def _executor(self) -> EnrichmentSweepExecutor:
        """Bind the current catalogue to one bounded sweep executor.

        Returns
        -------
        EnrichmentSweepExecutor
            Reader and guarded-write owner for the current catalogue.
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
                recency_start=self._selector.recency_offset - MAX_RECENCY_PROBES,
            )
        )

    async def enrich_once(
        self, generation: int, **options: typ.Unpack[EnrichmentReaderOptions]
    ) -> EnrichmentCounts:
        """Run one bounded unknown-activity and family-recency sweep.

        Returns
        -------
        EnrichmentCounts
            Counts of quiet activity and recency projections committed.
        """
        activity_candidates, recency_candidates = await self._selector.page(
            self._catalogue_sessions
        )
        if not activity_candidates and not recency_candidates:
            return EnrichmentCounts(0, 0)
        return await self._executor()._run_sweep(
            SweepRequest(
                generation=generation,
                activity_candidates=activity_candidates,
                recency_candidates=recency_candidates,
                readers=(
                    options.get("read_activity"),
                    options.get("read_show"),
                    options.get("read_idle_status"),
                ),
                owned_readers=options.get("_owned_readers"),
                show_port=options.get("_show_port"),
            )
        )

    async def run_forever(
        self,
        generation_supplier: cabc.Callable[[], int],
    ) -> None:
        """Run periodic unknown-activity and family-recency sweeps until cancelled."""
        activity_reader, show_reader = self._new_readers()
        try:
            await self._has_catalogue.wait()
            while True:
                try:
                    await self.enrich_once(
                        generation_supplier(),
                        _owned_readers=(activity_reader, show_reader),
                    )
                except OperationalError:
                    LOGGER.warning(
                        "Collector enrichment storage unavailable; retrying later."
                    )
                await asyncio.sleep(ENRICHMENT_SWEEP_INTERVAL_SECONDS)
        finally:
            await activity_reader.close()
            await show_reader.close()
