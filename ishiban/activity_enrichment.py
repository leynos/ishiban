"""Bounded collector enrichment for unknown activity and family recency.

This module replaces browser-driven viewport polling under ADR 0011 by
coordinating read-only ``lody session observe`` and ``lody session show``
probes under the collector's single shared Lody subprocess semaphore.
"""

import asyncio
import dataclasses as dc
import logging
import typing as typ

from sqlalchemy.exc import OperationalError

from ishiban.enrichment_candidates import (
    RecencyCandidate,
    UnknownActivityCandidate,
    build_targeted_envelope,
    select_recency_candidates,
    select_unknown_activity_candidates,
)
from ishiban.lazy_activity import LazyActivity
from ishiban.live_background_probe import epoch_ms, finite_timestamp
from ishiban.runtime_evidence import projection_activity_watermark
from ishiban.session_show import SessionShowMetadata, SessionShowReader
from ishiban.stale_active_reconciler import ReconcileStamp
from ishiban.storage.enrichment_writer import RecencyUpdate, WatermarkObservation
from ishiban.task_ownership import cancel_and_reap

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.domain import ObservedSession
    from ishiban.protocol import RawSession
    from ishiban.storage import Store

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


type ActivityReader = cabc.Callable[[str, int], cabc.Awaitable[ObservedSession | None]]
type ShowReader = cabc.Callable[[str, int], cabc.Awaitable[SessionShowMetadata | None]]


@dc.dataclass(frozen=True, slots=True)
class EnrichmentCounts:
    """Number of quiet activity and family-recency projections committed."""

    activity_enriched: int
    recency_enriched: int


class CollectorEnricher:
    """Coordinate bounded unknown-activity and family-recency sweeps.

    Both upstream readers share the collector's single Lody concurrency
    semaphore so background probes never contend across processes or sweepers.
    """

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
        self._checked_message_at: dict[str, float | None] = {}
        self._has_catalogue = asyncio.Event()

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

    def _seed_checked_timestamps(
        self, projections: cabc.Sequence[cabc.Mapping[str, object]]
    ) -> None:
        """Record baseline message times for already-checked family members."""
        raw_by_id = {row.id: row for row in self._catalogue_sessions}
        for proj in projections:
            session_id = proj.get("sessionId")
            if (
                not isinstance(session_id, str)
                or session_id in self._checked_message_at
            ):
                continue
            if proj.get("recencyChecked") is not True:
                continue
            watermark = projection_activity_watermark(proj) or 0
            if proj.get("recencyActivityEventId") != watermark:
                continue
            raw = raw_by_id.get(session_id)
            if raw is not None:
                self._checked_message_at[session_id] = finite_timestamp(
                    raw.last_message_at
                )

    async def enrich_once(
        self,
        generation: int,
        *,
        read_activity: ActivityReader | None = None,
        read_show: ShowReader | None = None,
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
        self._seed_checked_timestamps(projections)
        activity_candidates = select_unknown_activity_candidates(
            projections, self._catalogue_sessions
        )
        recency_candidates = select_recency_candidates(
            projections,
            self._catalogue_sessions,
            checked_message_at=self._checked_message_at,
        )
        if not activity_candidates and not recency_candidates:
            return EnrichmentCounts(0, 0)
        return await self._run_sweep(
            generation,
            activity_candidates,
            recency_candidates,
            readers=(read_activity, read_show),
        )

    async def _enrich_activity_one(
        self,
        candidate: UnknownActivityCandidate,
        generation: int,
        reader: ActivityReader,
    ) -> int:
        """Observe one unknown session and commit quiet persisted evidence.

        Returns
        -------
        int
            ``1`` when a quiet activity row was committed, else ``0``.
        """
        observed = await reader(
            candidate.session_id, candidate.expected_activity_event_id
        )
        if observed is None:
            return 0
        envelope = build_targeted_envelope(
            self.store.workspace_id,
            observed,
            ReconcileStamp(
                generation=generation,
                expected_activity_event_id=candidate.expected_activity_event_id,
                observed_at=self.clock_ms(),
            ),
            prefix="enrich",
        )
        cursor = await self.store.enrich_unknown_activity(
            WatermarkObservation(
                envelope=envelope,
                generation=generation,
                expected_activity_event_id=candidate.expected_activity_event_id,
            )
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
        metadata = await reader(
            candidate.session_id, candidate.expected_activity_event_id
        )
        if metadata is None:
            return 0
        cursor = await self.store.record_session_recency(
            RecencyUpdate(
                session_id=candidate.session_id,
                latest_history_at=metadata.latest_history_at,
                expected_activity_event_id=candidate.expected_activity_event_id,
                generation=generation,
            )
        )
        self._checked_message_at[candidate.session_id] = candidate.last_message_at
        return 1 if cursor is not None else 0

    async def _run_sweep(
        self,
        generation: int,
        activity_candidates: cabc.Sequence[UnknownActivityCandidate],
        recency_candidates: cabc.Sequence[RecencyCandidate],
        *,
        readers: tuple[ActivityReader | None, ShowReader | None],
    ) -> EnrichmentCounts:
        """Execute selected enrichment tasks and reap all owned subtasks.

        Returns
        -------
        EnrichmentCounts
            Counts of committed activity and recency updates.
        """
        injected_activity, injected_show = readers
        owned_activity, owned_show = (
            self._new_readers()
            if injected_activity is None or injected_show is None
            else (None, None)
        )
        act_reader = injected_activity or typ.cast("LazyActivity", owned_activity).read
        show_reader = injected_show or typ.cast("SessionShowReader", owned_show).read
        activity_tasks = [
            asyncio.create_task(
                self._enrich_activity_one(candidate, generation, act_reader)
            )
            for candidate in activity_candidates
        ]
        recency_tasks = [
            asyncio.create_task(
                self._enrich_recency_one(candidate, generation, show_reader)
            )
            for candidate in recency_candidates
        ]
        try:
            results = await asyncio.gather(*activity_tasks, *recency_tasks)
        finally:
            await cancel_and_reap((*activity_tasks, *recency_tasks))
            if owned_activity is not None:
                await owned_activity.close()
            if owned_show is not None:
                await owned_show.close()
        split = len(activity_tasks)
        return EnrichmentCounts(sum(results[:split]), sum(results[split:]))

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
