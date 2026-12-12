"""Bounded read-only reconciliation for stale active session projections.

For example, when a session finishes while the collector is offline, Lody's
workspace observer reconnects with metadata-only ``unknown`` snapshots, leaving
an earlier generation's ``running`` state in place. When the catalogue confirms
``status.type == "idle"``, this module fetches one verified persisted snapshot
via ``LazyActivity`` and commits it only if the session's execution watermark
has not moved on.
"""

import asyncio
import dataclasses as dc
import functools
import logging
import time
import typing as typ

from ishiban.domain import Envelope, ObservedSession
from ishiban.lazy_activity import LazyActivity
from ishiban.live_background_probe import epoch_ms, finite_timestamp
from ishiban.stale_active_candidates import (
    MAX_STALE_ACTIVE_RECONCILES as MAX_STALE_ACTIVE_RECONCILES,
)
from ishiban.stale_active_candidates import (
    CandidatePlanner,
    CandidateProjection,
    IdleCatalogueRow,
    StaleActiveCandidate,
)
from ishiban.stale_active_candidates import (
    select_stale_active_candidates as select_stale_active_candidates,
)
from ishiban.stale_active_scheduler import StaleActiveScheduler
from ishiban.storage.collector_boundary import storage_call
from ishiban.storage.projection_evidence import projection_evidence
from ishiban.task_ownership import cancel_and_reap

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.protocol import RawSession
    from ishiban.storage import Store

LOGGER = logging.getLogger(__name__)

STALE_ACTIVE_CONCURRENCY = 4
type SessionReader = cabc.Callable[[str, int], cabc.Awaitable[ObservedSession | None]]
# None means an unavailable read or a session ineligible for persisted evidence.
type ReaderFactory = cabc.Callable[[], LazyActivity]


@dc.dataclass(frozen=True, slots=True)
class StaleActiveOptions:
    """Bundle reconciler clock, reader, pacing, and publication dependencies."""

    executable: str = "lody"
    clock_ms: cabc.Callable[[], int] = epoch_ms
    publication_lock: asyncio.Lock | None = None
    reader_factory: ReaderFactory | None = None
    read_session: SessionReader | None = None
    sleep: cabc.Callable[[float], cabc.Awaitable[None]] = asyncio.sleep


def _idle_catalogue_rows(sessions: cabc.Sequence[RawSession]) -> list[IdleCatalogueRow]:
    """Adapt validated Lody catalogue rows to domain selection inputs.

    Returns
    -------
    list[IdleCatalogueRow]
        Idle identities with finite recency and archive facts.
    """
    return [
        IdleCatalogueRow(
            row.id, row.is_archived, finite_timestamp(row.last_message_at) or 0.0
        )
        for row in sessions
        if row.status is not None and row.status.type == "idle"
    ]


def _snapshot_candidates(raw_sessions: object) -> list[CandidateProjection]:
    """Adapt stored projections to typed candidate policy inputs.

    Returns
    -------
    list[CandidateProjection]
        Valid session identities paired with decoded evidence.
    """
    if not isinstance(raw_sessions, list):
        return []
    projections: list[CandidateProjection] = []
    for item in raw_sessions:
        if not isinstance(item, dict):
            continue
        session_id = item.get("sessionId")
        if isinstance(session_id, str):
            row = typ.cast("cabc.Mapping[str, object]", item)
            projections.append(
                CandidateProjection(session_id, projection_evidence(row))
            )
    return projections


@dc.dataclass(frozen=True, slots=True)
class ReconcileStamp:
    """Generation, watermark, and wall-clock timestamp for one reconcile event."""

    generation: int
    expected_activity_event_id: int
    observed_at: int


@dc.dataclass(frozen=True, slots=True)
class _SweepContext:
    """Carry one bounded sweep's reader and catalogue revision fence."""

    generation: int
    catalogue_revision: int
    reader: SessionReader
    semaphore: asyncio.Semaphore


@dc.dataclass(slots=True)
class _SweepOutcomes:
    """Bounded aggregate outcomes with no session or workspace identifiers."""

    unavailable: int = 0
    not_synced: int = 0
    catalogue_changed: int = 0
    watermark_moved: int = 0
    committed: int = 0


def build_reconcile_envelope(
    workspace_id: str,
    observed: ObservedSession,
    stamp: ReconcileStamp,
) -> Envelope:
    """Wrap one targeted persisted observation in a deduplicatable v1 envelope.

    Returns
    -------
    Envelope
        Snapshot envelope with a deterministic per-generation stream identity.
    """
    stream_id = (
        f"reconcile:{stamp.generation}:{observed.session_id}"
        f":{stamp.expected_activity_event_id}"
    )
    return Envelope(
        version=1,
        stream_id=stream_id,
        sequence=1,
        observed_at=stamp.observed_at,
        workspace_id=workspace_id,
        type="snapshot",
        session_id=observed.session_id,
        session=observed,
    )


class StaleActiveReconciler:
    """Refresh stale active projections with bounded single-session observes.

    For example, when a session finishes while the collector is stopped and the
    workspace observer emits metadata-only snapshots on reconnect, this service
    queries ``lody session observe --json`` through ``LazyActivity`` and commits
    persisted evidence atomically under the store's execution watermark guard.
    """

    def __init__(
        self,
        store: Store,
        workspace: str,
        options: StaleActiveOptions | None = None,
    ) -> None:
        """Bind the storage fence and generation-scoped reader dependencies."""
        selected = StaleActiveOptions() if options is None else options
        self.store = store
        self.workspace = workspace
        self.executable = selected.executable
        self.clock_ms = selected.clock_ms
        self._reader_factory = selected.reader_factory or self._create_reader
        self.reader = self._reader_factory()
        self._read_session = selected.read_session
        self._sleep = selected.sleep
        self._catalogue_sessions: tuple[RawSession, ...] = ()
        self._catalogue_revision = 0
        self._planner = CandidatePlanner()
        self.publication_lock = selected.publication_lock or asyncio.Lock()
        self._has_catalogue = asyncio.Event()

    def _create_reader(self) -> LazyActivity:
        """Create a real bounded reader for this workspace.

        Returns
        -------
        LazyActivity
            A persisted-observation reader that can clear stale active state.
        """
        return LazyActivity.with_unknown_persisted(
            self.store.workspace_id, self.workspace, self.executable
        )

    def note_catalogue(self, sessions: cabc.Sequence[RawSession]) -> None:
        """Record the latest catalogue rows and wake reconciliation."""
        self._catalogue_sessions = tuple(sessions)
        self._catalogue_revision += 1
        self._has_catalogue.set()

    async def reconcile_once(
        self,
        generation: int,
        *,
        read_session: SessionReader | None = None,
        worker_reader: LazyActivity | None = None,
    ) -> int:
        """Refresh up to ``MAX_STALE_ACTIVE_RECONCILES`` stale active sessions.

        A generation-owned worker reader receives the catalogue revision
        captured after the snapshot; injected test readers remain unmodified.

        Returns
        -------
        int
            Number of stale sessions reconciled with fresh persisted evidence.
        """
        started_at = time.monotonic()
        snapshot = await storage_call(self.store.snapshot())
        raw_sessions = snapshot.get("sessions")
        if not isinstance(raw_sessions, list):
            return 0
        candidates = self._planner.next_page(
            _snapshot_candidates(raw_sessions),
            _idle_catalogue_rows(self._catalogue_sessions),
            generation=generation,
        )
        if not candidates:
            self._log_sweep(0, _SweepOutcomes(), started_at)
            return 0
        selected_reader = read_session or self._read_session
        if selected_reader is None:
            owned_reader = self.reader if worker_reader is None else worker_reader
            selected_reader = functools.partial(
                owned_reader.read,
                catalogue_revision=self._catalogue_revision,
            )
        context = _SweepContext(
            generation=generation,
            catalogue_revision=self._catalogue_revision,
            reader=selected_reader,
            semaphore=asyncio.Semaphore(STALE_ACTIVE_CONCURRENCY),
        )
        reconciled = 0
        outcomes = _SweepOutcomes()

        async def _refresh_one(candidate: StaleActiveCandidate) -> None:
            """Fetch and atomically commit one candidate's persisted snapshot."""
            nonlocal reconciled
            if await self._reconcile_candidate(candidate, context, outcomes):
                reconciled += 1

        tasks = [asyncio.create_task(_refresh_one(item)) for item in candidates]
        try:
            await asyncio.gather(*tasks)
        finally:
            await cancel_and_reap(tasks)
        self._log_sweep(len(candidates), outcomes, started_at)
        return reconciled

    @staticmethod
    def _log_sweep(
        candidates: int, outcomes: _SweepOutcomes, started_at: float
    ) -> None:
        """Report fixed, redacted aggregate counts for one completed sweep."""
        LOGGER.info(
            "operation=stale_active_reconcile candidates=%d committed=%d "
            "unavailable=%d not_synced=%d catalogue_changed=%d "
            "watermark_moved=%d elapsed_ms=%d",
            candidates,
            outcomes.committed,
            outcomes.unavailable,
            outcomes.not_synced,
            outcomes.catalogue_changed,
            outcomes.watermark_moved,
            int((time.monotonic() - started_at) * 1000),
        )

    async def _reconcile_candidate(
        self,
        candidate: StaleActiveCandidate,
        context: _SweepContext,
        outcomes: _SweepOutcomes,
    ) -> bool:
        """Publish one synced result only while its catalogue revision is current.

        Returns
        -------
        bool
            Whether the targeted result committed fresh persisted evidence.
        """
        async with context.semaphore:
            observed = await context.reader(
                candidate.session_id, candidate.expected_activity_event_id
            )
        if observed is None:
            outcomes.unavailable += 1
            return False
        if observed.freshness != "synced":
            outcomes.not_synced += 1
            return False
        async with self.publication_lock:
            if context.catalogue_revision != self._catalogue_revision:
                outcomes.catalogue_changed += 1
                return False
            envelope = build_reconcile_envelope(
                self.store.workspace_id,
                observed,
                ReconcileStamp(
                    generation=context.generation,
                    expected_activity_event_id=candidate.expected_activity_event_id,
                    observed_at=self.clock_ms(),
                ),
            )
            cursor = await storage_call(
                self.store.reconcile_stale_observation(
                    envelope,
                    context.generation,
                    expected_activity_event_id=candidate.expected_activity_event_id,
                )
            )
            if cursor is None:
                outcomes.watermark_moved += 1
            else:
                outcomes.committed += 1
            return cursor is not None

    async def run_forever(
        self,
        generation_supplier: cabc.Callable[[], int],
    ) -> None:
        """Reconcile stale active sessions periodically until cancelled."""
        reader = self._reader_factory()
        try:
            await self._has_catalogue.wait()
            scheduler = StaleActiveScheduler(
                lambda: self.reconcile_once(
                    generation_supplier(), worker_reader=reader
                ),
                self._sleep,
            )
            await scheduler.run()
        finally:
            try:
                await reader.close()
            finally:
                self._catalogue_sessions = ()
                self._has_catalogue.clear()
