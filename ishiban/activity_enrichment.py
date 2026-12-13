"""Bounded collector activity and family-recency enrichment."""

import asyncio
import dataclasses as dc
import functools
import logging
import typing as typ

from sqlalchemy.exc import OperationalError

from ishiban.enrichment_candidates import (
    MAX_RECENCY_PROBES,
    MAX_UNKNOWN_ACTIVITY_PROBES,
    RecencyCandidate,
    UnknownActivityCandidate,
    reconcile_idle_contradiction,
    select_recency_candidates,
    select_unknown_activity_candidates,
)
from ishiban.enrichment_envelopes import build_targeted_envelope
from ishiban.lazy_activity import LazyActivity
from ishiban.live_background_probe import epoch_ms
from ishiban.runtime_evidence import STALE_ACTIVE_STATES, RecencyUpdate
from ishiban.session_show import SessionShowMetadata, SessionShowReader
from ishiban.session_status import read_confirmed_idle_status
from ishiban.stale_active_reconciler import IdleStatusReader, ReconcileStamp
from ishiban.storage.enrichment_writer import (
    WatermarkObservation,
    enrich_unknown_activity,
    record_session_recency,
)
from ishiban.task_ownership import run_bounded_workers

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.domain import ObservedSession
    from ishiban.protocol import RawSession
    from ishiban.storage import Store

LOGGER = logging.getLogger(__name__)

COLLECTOR_LODY_CONCURRENCY = 4
ENRICHMENT_WORKER_CONCURRENCY = 2
ENRICHMENT_SWEEP_INTERVAL_SECONDS = 60.0


def make_lody_semaphore() -> asyncio.Semaphore:
    """Create the collector's shared Lody subprocess concurrency semaphore.

    Returns
    -------
    asyncio.Semaphore
        Shared semaphore capping concurrent enrichment CLI children.
    """
    return asyncio.Semaphore(COLLECTOR_LODY_CONCURRENCY)


type ActivityReader = cabc.Callable[[str, int], cabc.Awaitable[ObservedSession | None]]
type ShowReader = cabc.Callable[[str, int], cabc.Awaitable[SessionShowMetadata | None]]


@dc.dataclass(frozen=True, slots=True)
class EnrichmentCounts:
    """Number of quiet activity and family-recency projections committed."""

    activity_enriched: int
    recency_enriched: int


@dc.dataclass(frozen=True, slots=True)
class _SweepReaders:
    """Resolved async readers for one enrichment sweep."""

    activity: ActivityReader
    show: ShowReader
    idle_status: IdleStatusReader


class CollectorEnricher:
    """Coordinate bounded unknown-activity and family-recency sweeps."""

    def __init__(
        self,
        store: Store,
        workspace: str,
        executable: str = "lody",
        *,
        clock_ms: cabc.Callable[[], int] = epoch_ms,
    ) -> None:
        """Bind store, workspace selector, CLI executable, and clock."""
        self.store = store
        self.workspace = workspace
        self.executable = executable
        self.clock_ms = clock_ms
        self.semaphore = asyncio.Semaphore(COLLECTOR_LODY_CONCURRENCY)
        self._catalogue_sessions: tuple[RawSession, ...] = ()
        self._has_catalogue = asyncio.Event()
        self._activity_offset = 0
        self._recency_offset = 0

    def note_catalogue(self, sessions: cabc.Sequence[RawSession]) -> None:
        """Record the latest catalogue rows and wake periodic enrichment."""
        self._catalogue_sessions = tuple(sessions)
        self._has_catalogue.set()

    def _new_readers(self) -> tuple[LazyActivity, SessionShowReader]:
        """Build fresh bounded readers sharing the collector semaphore.

        Returns
        -------
        tuple[LazyActivity, SessionShowReader]
            Activity and session-show readers for one generation lifecycle.
        """
        activity = LazyActivity(
            self.store.workspace_id, self.workspace, self.executable
        )
        activity.semaphore = self.semaphore
        show = SessionShowReader(
            self.store.workspace_id,
            self.workspace,
            self.executable,
            semaphore=self.semaphore,
        )
        return activity, show

    async def _sidecar_active_ids(
        self, projections: cabc.Sequence[cabc.Mapping[str, object]]
    ) -> frozenset[str]:
        """Identify unknown journal rows currently showing active via sidecar overlay.

        Returns
        -------
        frozenset[str]
            Session IDs whose legacy sidecar overlay reports a stale active state.
        """
        unknown = [
            dict(item)
            for item in projections
            if item.get("state") == "unknown" and item.get("removed") is not True
        ]
        if not unknown:
            return frozenset()
        overlaid = await self.store.restore_activity(unknown)
        return frozenset(
            sid
            for item in overlaid
            if item.get("state") in STALE_ACTIVE_STATES
            and isinstance((sid := item.get("sessionId")), str)
        )

    async def enrich_once(
        self,
        generation: int,
        *,
        read_activity: ActivityReader | None = None,
        read_show: ShowReader | None = None,
        read_idle_status: IdleStatusReader | None = None,
    ) -> EnrichmentCounts:
        """Run one bounded unknown-activity and family-recency sweep.

        Returns
        -------
        EnrichmentCounts
            Counts of quiet activity and recency projections committed.
        """
        snapshot = await self.store.snapshot()
        raw_sessions = snapshot.get("sessions")
        if not isinstance(raw_sessions, list):
            return EnrichmentCounts(0, 0)
        projections = [
            typ.cast("cabc.Mapping[str, object]", item)
            for item in raw_sessions
            if isinstance(item, dict)
        ]
        sidecar_active = await self._sidecar_active_ids(projections)
        activity_candidates = select_unknown_activity_candidates(
            projections,
            self._catalogue_sessions,
            prioritized_ids=sidecar_active,
            start_at=self._activity_offset,
        )
        recency_candidates = select_recency_candidates(
            projections,
            self._catalogue_sessions,
            checked_message_at={},
            start_at=self._recency_offset,
        )
        self._activity_offset += MAX_UNKNOWN_ACTIVITY_PROBES
        self._recency_offset += MAX_RECENCY_PROBES
        if not activity_candidates and not recency_candidates:
            return EnrichmentCounts(0, 0)
        return await self._run_sweep(
            generation,
            activity_candidates,
            recency_candidates,
            readers=(read_activity, read_show, read_idle_status),
        )

    async def _enrich_activity_one(
        self,
        candidate: UnknownActivityCandidate,
        generation: int,
        readers: _SweepReaders,
    ) -> int:
        """Observe one unknown session and commit quiet persisted evidence.

        Returns
        -------
        int
            ``1`` when a quiet activity row was committed, else ``0``.
        """
        observed = await readers.activity(
            candidate.session_id, candidate.expected_activity_event_id
        )
        if observed is None:
            return 0
        if observed.source != "persisted" or observed.freshness != "synced":
            return 0
        if candidate.catalogue_idle and observed.state in STALE_ACTIVE_STATES:
            is_idle = await readers.idle_status(candidate.session_id)
            observed = reconcile_idle_contradiction(
                observed, is_confirmed_idle=is_idle is True
            )
        envelope = build_targeted_envelope(
            self.store.workspace_id,
            observed,
            ReconcileStamp(
                generation=generation,
                expected_activity_event_id=candidate.expected_activity_event_id,
                observed_at=self.clock_ms(),
            ),
            prefix=f"enrich:{candidate.expected_enrichment_fence_id}",
        )
        cursor = await enrich_unknown_activity(
            self.store.enrichment,
            WatermarkObservation(
                envelope=envelope,
                generation=generation,
                expected_activity_event_id=candidate.expected_activity_event_id,
                expected_enrichment_fence_id=candidate.expected_enrichment_fence_id,
            ),
        )
        return 1 if cursor is not None else 0

    async def _enrich_recency_one(
        self,
        candidate: RecencyCandidate,
        generation: int,
        reader: ShowReader,
    ) -> int:
        """Probe one multi-session family member and persist its recency.

        Returns
        -------
        int
            ``1`` when a recency projection changed and was committed, else ``0``.
        """
        basis = candidate.expected_activity_event_id
        owner = getattr(reader, "__self__", None)
        if isinstance(owner, SessionShowReader):
            metadata = await owner.read(
                candidate.session_id,
                basis,
                message_at=candidate.last_message_at,
            )
        else:
            metadata = await reader(candidate.session_id, basis)
        if metadata is None:
            return 0
        cursor = await record_session_recency(
            self.store.enrichment,
            RecencyUpdate(
                session_id=candidate.session_id,
                latest_history_at=metadata.latest_history_at,
                expected_activity_event_id=basis,
                generation=generation,
                message_at=candidate.last_message_at,
                expected_enrichment_fence_id=candidate.expected_enrichment_fence_id,
                expected_stored_message_time_null=candidate.expected_stored_message_time_null,
            ),
        )
        return 1 if cursor is not None else 0

    def _resolve_readers(
        self,
        readers: tuple[
            ActivityReader | None, ShowReader | None, IdleStatusReader | None
        ],
    ) -> tuple[_SweepReaders, tuple[LazyActivity, SessionShowReader] | None]:
        """Resolve injected or fresh owned readers for one enrichment sweep.

        Returns
        -------
        tuple[_SweepReaders, tuple[LazyActivity, SessionShowReader] | None]
            Resolved reader bundle and any owned readers to close afterwards.
        """
        injected_activity, injected_show, injected_idle = readers
        idle_reader: IdleStatusReader = injected_idle or functools.partial(
            read_confirmed_idle_status,
            self.workspace,
            executable=self.executable,
            semaphore=self.semaphore,
        )
        if injected_activity is not None and injected_show is not None:
            return _SweepReaders(injected_activity, injected_show, idle_reader), None
        owned_activity, owned_show = self._new_readers()
        return (
            _SweepReaders(
                injected_activity or owned_activity.read,
                injected_show or owned_show.read,
                idle_reader,
            ),
            (owned_activity, owned_show),
        )

    async def _run_sweep(
        self,
        generation: int,
        activity_candidates: cabc.Sequence[UnknownActivityCandidate],
        recency_candidates: cabc.Sequence[RecencyCandidate],
        *,
        readers: tuple[
            ActivityReader | None, ShowReader | None, IdleStatusReader | None
        ],
    ) -> EnrichmentCounts:
        """Execute selected enrichment tasks through a bounded worker pool.

        Returns
        -------
        EnrichmentCounts
            Counts of committed activity and recency updates.
        """
        resolved, owned = self._resolve_readers(readers)
        read_show = resolved.show
        counts = [0, 0]

        async def _run_activity(candidate: UnknownActivityCandidate) -> None:
            """Process one unknown-activity candidate sequentially per worker."""
            enriched = await self._enrich_activity_one(candidate, generation, resolved)
            counts[0] += enriched

        async def _run_recency(candidate: RecencyCandidate) -> None:
            """Process one family-recency candidate sequentially per worker."""
            enriched = await self._enrich_recency_one(candidate, generation, read_show)
            counts[1] += enriched

        try:
            await run_bounded_workers(
                activity_candidates,
                _run_activity,
                concurrency=ENRICHMENT_WORKER_CONCURRENCY,
            )
            if counts[0]:
                snapshot = await self.store.snapshot()
                if isinstance(sessions := snapshot.get("sessions"), list):
                    recency_candidates = select_recency_candidates(
                        [
                            typ.cast("cabc.Mapping[str, object]", item)
                            for item in sessions
                            if isinstance(item, dict)
                        ],
                        self._catalogue_sessions,
                        checked_message_at={},
                        start_at=self._recency_offset - MAX_RECENCY_PROBES,
                    )
            await run_bounded_workers(
                recency_candidates,
                _run_recency,
                concurrency=ENRICHMENT_WORKER_CONCURRENCY,
            )
        finally:
            if owned is not None:
                await owned[0].close()
                await owned[1].close()
        return EnrichmentCounts(counts[0], counts[1])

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
                        read_activity=activity_reader.read,
                        read_show=show_reader.read,
                    )
                except OperationalError:
                    LOGGER.warning(
                        "Collector enrichment storage unavailable; retrying later."
                    )
                await asyncio.sleep(ENRICHMENT_SWEEP_INTERVAL_SECONDS)
        finally:
            await activity_reader.close()
            await show_reader.close()
