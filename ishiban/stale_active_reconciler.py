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
import typing as typ

from sqlalchemy.exc import OperationalError

from ishiban.enrichment_candidates import (
    build_targeted_envelope,
    priority_order_key,
    reconcile_idle_contradiction,
)
from ishiban.lazy_activity import LazyActivity
from ishiban.live_background_probe import epoch_ms, finite_timestamp
from ishiban.runtime_evidence import (
    STALE_ACTIVE_STATES,
    is_stale_active_projection,
    projection_activity_watermark,
)
from ishiban.session_status import read_confirmed_idle_status
from ishiban.storage.enrichment_writer import reconcile_stale_observation
from ishiban.task_ownership import run_bounded_workers

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.domain import Envelope, ObservedSession
    from ishiban.protocol import RawSession
    from ishiban.storage import Store

LOGGER = logging.getLogger(__name__)

MAX_STALE_ACTIVE_RECONCILES = 64
STALE_ACTIVE_CONCURRENCY = 2
STALE_ACTIVE_SWEEP_INTERVAL_SECONDS = 60.0

type SessionReader = cabc.Callable[[str, int], cabc.Awaitable[ObservedSession | None]]
type IdleStatusReader = cabc.Callable[[str], cabc.Awaitable[bool | None]]


@dc.dataclass(frozen=True, slots=True)
class StaleActiveCandidate:
    """One stale active projection contradicted by an idle catalogue row."""

    session_id: str
    expected_activity_event_id: int
    is_archived: bool
    last_message_at: float


def select_stale_active_candidates(
    projections: cabc.Sequence[cabc.Mapping[str, object]],
    catalogue_sessions: cabc.Sequence[RawSession],
    *,
    generation: int,
) -> list[StaleActiveCandidate]:
    """Select bounded stale active sessions whose catalogue row reports idle.

    Unarchived sessions are prioritized ahead of archived sessions, ordered by
    most recent ``lastMessageAt`` descending and then by session ID.

    Returns
    -------
    list[StaleActiveCandidate]
        At most ``MAX_STALE_ACTIVE_RECONCILES`` verified candidates to refresh.
    """
    return _ordered_stale_candidates(
        projections, catalogue_sessions, generation=generation
    )[:MAX_STALE_ACTIVE_RECONCILES]


def _ordered_stale_candidates(
    projections: cabc.Sequence[cabc.Mapping[str, object]],
    catalogue_sessions: cabc.Sequence[RawSession],
    *,
    generation: int,
) -> list[StaleActiveCandidate]:
    """Order all verified idle contradictions before a bounded rotating sweep.

    Returns
    -------
    list[StaleActiveCandidate]
        Eligible candidates with unarchived and recent sessions first.
    """
    idle_rows = {
        row.id: row
        for row in catalogue_sessions
        if row.status is not None and row.status.type == "idle"
    }
    if not idle_rows:
        return []
    candidates: list[StaleActiveCandidate] = []
    for projection in projections:
        candidate = _candidate_for_idle_row(projection, idle_rows, generation)
        if candidate is not None:
            candidates.append(candidate)
    candidates.sort(
        key=lambda item: priority_order_key(
            is_archived=item.is_archived,
            last_message_at=item.last_message_at,
            session_id=item.session_id,
        )
    )
    return candidates


def _candidate_for_idle_row(
    projection: cabc.Mapping[str, object],
    idle_rows: cabc.Mapping[str, RawSession],
    generation: int,
) -> StaleActiveCandidate | None:
    """Resolve an idle catalogue row against one stale active projection.

    For example, an idle row with a current-generation projection yields no
    candidate because the projection is already fresh.

    Returns
    -------
    StaleActiveCandidate or None
        The verified candidate, or ``None`` when identity or age disqualifies it.
    """
    session_id = projection.get("sessionId")
    if not isinstance(session_id, str) or session_id not in idle_rows:
        return None
    if not is_stale_active_projection(projection, generation=generation):
        return None
    row = idle_rows[session_id]
    return StaleActiveCandidate(
        session_id=session_id,
        expected_activity_event_id=projection_activity_watermark(projection) or 0,
        is_archived=row.is_archived,
        last_message_at=finite_timestamp(row.last_message_at) or 0.0,
    )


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
    idle_reader: IdleStatusReader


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
    return build_targeted_envelope(workspace_id, observed, stamp, prefix="reconcile")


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
        executable: str = "lody",
        *,
        clock_ms: cabc.Callable[[], int] = epoch_ms,
    ) -> None:
        """Bind store, workspace selector, shared ``LazyActivity``, and clock."""
        self.store = store
        self.workspace = workspace
        self.executable = executable
        self.clock_ms = clock_ms
        self.reader = LazyActivity.with_unknown_persisted(
            store.workspace_id, workspace, executable
        )
        self._catalogue_sessions: tuple[RawSession, ...] = ()
        self._catalogue_revision = 0
        self._candidate_offset = 0
        self.publication_lock = asyncio.Lock()
        self._has_catalogue = asyncio.Event()

    def _new_reader(self) -> LazyActivity:
        """Create one generation-scoped reader sharing the collector semaphore.

        Returns
        -------
        LazyActivity
            Fresh observer reader closed when the active collector generation ends.
        """
        reader = LazyActivity.with_unknown_persisted(
            self.store.workspace_id, self.workspace, self.executable
        )
        reader.semaphore = self.reader.semaphore
        return reader

    def note_catalogue(self, sessions: cabc.Sequence[RawSession]) -> None:
        """Record the latest catalogue rows and wake reconciliation."""
        self._catalogue_sessions = tuple(sessions)
        self._catalogue_revision += 1
        self._has_catalogue.set()

    def _next_candidates(
        self,
        projections: cabc.Sequence[cabc.Mapping[str, object]],
        generation: int,
    ) -> list[StaleActiveCandidate]:
        """Rotate one bounded page through all currently eligible sessions.

        Returns
        -------
        list[StaleActiveCandidate]
            At most 64 candidates for this sweep.
        """
        ordered = _ordered_stale_candidates(
            projections, self._catalogue_sessions, generation=generation
        )
        if not ordered:
            return []
        start = self._candidate_offset % len(ordered)
        selected = (ordered[start:] + ordered[:start])[:MAX_STALE_ACTIVE_RECONCILES]
        self._candidate_offset += len(selected)
        return selected

    async def reconcile_once(
        self,
        generation: int,
        *,
        read_session: SessionReader | None = None,
        worker_reader: LazyActivity | None = None,
        read_idle_status: IdleStatusReader | None = None,
    ) -> int:
        """Refresh up to ``MAX_STALE_ACTIVE_RECONCILES`` stale active sessions.

        A generation-owned worker reader receives the catalogue revision
        captured after the snapshot; injected test readers remain unmodified.

        Returns
        -------
        int
            Number of stale sessions reconciled with fresh persisted evidence.
        """
        snapshot = await self.store.snapshot()
        raw_sessions = snapshot.get("sessions")
        if not isinstance(raw_sessions, list):
            return 0
        projections = [
            typ.cast("cabc.Mapping[str, object]", item)
            for item in raw_sessions
            if isinstance(item, dict)
        ]
        candidates = self._next_candidates(projections, generation)
        if not candidates:
            return 0
        selected_reader = read_session
        if selected_reader is None:
            owned_reader = self.reader if worker_reader is None else worker_reader
            selected_reader = functools.partial(
                owned_reader.read,
                catalogue_revision=self._catalogue_revision,
            )
        idle_reader: IdleStatusReader = (
            read_idle_status
            if read_idle_status is not None
            else functools.partial(
                read_confirmed_idle_status,
                self.workspace,
                executable=self.executable,
                semaphore=self.reader.semaphore,
            )
        )
        context = _SweepContext(
            generation=generation,
            catalogue_revision=self._catalogue_revision,
            reader=selected_reader,
            idle_reader=idle_reader,
        )
        reconciled = 0

        async def _refresh_one(candidate: StaleActiveCandidate) -> None:
            """Count one watermark-guarded targeted refresh."""
            nonlocal reconciled
            if await self._reconcile_candidate(candidate, context):
                reconciled += 1

        await run_bounded_workers(
            candidates, _refresh_one, concurrency=STALE_ACTIVE_CONCURRENCY
        )
        return reconciled

    async def _reconcile_candidate(
        self, candidate: StaleActiveCandidate, context: _SweepContext
    ) -> bool:
        """Publish one synced result only while its catalogue revision is current.

        Returns
        -------
        bool
            Whether the targeted result committed fresh persisted evidence.
        """
        observed = await context.reader(
            candidate.session_id, candidate.expected_activity_event_id
        )
        if observed is None or observed.freshness != "synced":
            return False
        if observed.state in STALE_ACTIVE_STATES:
            is_idle = await context.idle_reader(candidate.session_id)
            observed = reconcile_idle_contradiction(
                observed, is_confirmed_idle=is_idle is True
            )
        async with self.publication_lock:
            if context.catalogue_revision != self._catalogue_revision:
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
            cursor = await reconcile_stale_observation(
                self.store.enrichment,
                envelope,
                context.generation,
                expected_activity_event_id=candidate.expected_activity_event_id,
            )
            return cursor is not None

    async def run_forever(
        self,
        generation_supplier: cabc.Callable[[], int],
    ) -> None:
        """Reconcile stale active sessions periodically until cancelled."""
        reader = self._new_reader()
        try:
            await self._has_catalogue.wait()
            while True:
                try:
                    await self.reconcile_once(
                        generation_supplier(), worker_reader=reader
                    )
                except OperationalError:
                    LOGGER.warning(
                        "Stale-active reconciliation storage unavailable; retrying."
                    )
                await asyncio.sleep(STALE_ACTIVE_SWEEP_INTERVAL_SECONDS)
        finally:
            try:
                await reader.close()
            finally:
                self._catalogue_sessions = ()
                self._has_catalogue.clear()
