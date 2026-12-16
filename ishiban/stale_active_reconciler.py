"""Bounded read-only reconciliation for stale active session projections.

For example, when a session finishes while the collector is offline, Lody's
workspace observer reconnects with metadata-only ``unknown`` snapshots, leaving
an earlier generation's ``running`` state in place. When the catalogue confirms
``status.type == "idle"``, this module fetches one verified persisted snapshot
via ``LazyActivity`` and commits it only if the session's execution watermark
has not moved on.

``stale_active_candidates`` adapts catalogue rows and selects candidates;
``stale_active_read`` classifies typed read outcomes without side effects.
This reconciler owns the guarded commit and publication fence, while
``stale_active_diagnostics`` counts and logs aggregate sweep outcomes.
"""

import asyncio
import contextlib
import dataclasses as dc
import functools
import time
import typing as typ

from ishiban.enrichment_candidates import reconcile_idle_contradiction
from ishiban.enrichment_envelopes import build_targeted_envelope
from ishiban.lazy_activity import LazyActivity
from ishiban.live_background_probe import epoch_ms
from ishiban.runtime_evidence import STALE_ACTIVE_STATES
from ishiban.session_status import read_confirmed_idle_status
from ishiban.stale_active_candidates import (
    MAX_STALE_ACTIVE_RECONCILES as MAX_STALE_ACTIVE_RECONCILES,
)
from ishiban.stale_active_candidates import (
    CandidatePlanner,
    StaleActiveCandidate,
    activity_catalogue_rows,
)
from ishiban.stale_active_candidates import (
    select_stale_active_candidates as select_stale_active_candidates,
)
from ishiban.stale_active_diagnostics import SweepOutcomes, log_sweep
from ishiban.stale_active_read import (
    ReadOutcome,
    RejectedReconcileRead,
    classify_reconcile_read,
)
from ishiban.stale_active_scheduler import StaleActiveScheduler
from ishiban.storage.collector_boundary import storage_call
from ishiban.storage.enrichment_writer import reconcile_stale_observation
from ishiban.storage.projection_evidence import candidate_projections
from ishiban.task_ownership import run_bounded_workers

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.domain import Envelope, ObservedSession
    from ishiban.protocol import RawSession
    from ishiban.storage import Store

_INVALID_SESSIONS = "Malformed store snapshot: sessions must be a list."
STALE_ACTIVE_CONCURRENCY = 2
type IdleStatusReader = cabc.Callable[[str], cabc.Awaitable[bool | None]]
type SessionReader = cabc.Callable[[str, int], cabc.Awaitable[ReadOutcome]]


class TargetedReader(typ.Protocol):
    """One generation-owned targeted reader with explicit close ownership."""

    async def read_outcome(
        self, session_id: str, revision: int, *, catalogue_revision: int | None = None
    ) -> ReadOutcome:
        """Return the typed persisted observation or failure category."""
        ...

    async def close(self) -> None:
        """Cancel and reap any reader-owned work."""
        ...


type ReaderFactory = cabc.Callable[[], TargetedReader]


@dc.dataclass(frozen=True, slots=True)
class StaleActiveOptions:
    """Bundle reconciler clock, reader, pacing, and publication dependencies."""

    executable: str = "lody"
    clock_ms: cabc.Callable[[], int] = epoch_ms
    clock_monotonic: cabc.Callable[[], float] = time.monotonic
    publication_scope: (
        cabc.Callable[[], contextlib.AbstractAsyncContextManager[None]] | None
    ) = None
    reader_factory: ReaderFactory | None = None
    read_idle_status: IdleStatusReader | None = None
    semaphore: asyncio.Semaphore | None = None
    sleep: cabc.Callable[[float], cabc.Awaitable[None]] | None = None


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
        options: StaleActiveOptions | None = None,
    ) -> None:
        """Bind the storage fence and generation-scoped reader dependencies."""
        selected = StaleActiveOptions() if options is None else options
        self.store = store
        self.workspace = workspace
        self.executable = selected.executable
        self.semaphore = selected.semaphore or asyncio.Semaphore(
            STALE_ACTIVE_CONCURRENCY
        )
        self._read_idle_status = selected.read_idle_status
        self.clock_ms = selected.clock_ms
        self.clock_monotonic = selected.clock_monotonic
        self._reader_factory = selected.reader_factory or self._create_reader
        self._sleep = selected.sleep or self._wait_for_refresh
        self._catalogue_sessions: tuple[RawSession, ...] = ()
        self._catalogue_revision = 0
        self._planner = CandidatePlanner()
        self._publication_lock = asyncio.Lock()
        self._publication_scope = selected.publication_scope or (
            lambda: self._publication_lock
        )
        self._has_catalogue = asyncio.Event()

    def _create_reader(self) -> LazyActivity:
        """Create a real bounded reader for this workspace.

        Returns
        -------
        LazyActivity
            A persisted-observation reader that can clear stale active state.
        """
        return LazyActivity.with_unknown_persisted(
            self.store.workspace_id,
            self.workspace,
            self.executable,
            semaphore=self.semaphore,
        )

    def note_catalogue(self, sessions: cabc.Sequence[RawSession]) -> None:
        """Record the latest catalogue rows and wake reconciliation."""
        self._catalogue_sessions = tuple(sessions)
        self._catalogue_revision += 1
        self._has_catalogue.set()

    @contextlib.asynccontextmanager
    async def _owned_reader(self) -> cabc.AsyncIterator[TargetedReader]:
        """Close one generation-scoped reader on success or cancellation.

        Yields
        ------
        TargetedReader
            The fresh reader owned by this entrypoint.
        """
        reader = self._reader_factory()
        try:
            yield reader
        finally:
            await reader.close()

    async def reconcile_once(
        self,
        generation: int,
    ) -> int:
        """Refresh up to ``MAX_STALE_ACTIVE_RECONCILES`` stale active sessions.

        One direct call owns a reader; the periodic worker reuses one reader
        only for its own generation lifetime.

        Returns
        -------
        int
            Number of stale sessions reconciled with fresh persisted evidence.
        """
        async with self._owned_reader() as reader:
            return await self._reconcile_once(generation, reader)

    async def _reconcile_once(self, generation: int, reader: TargetedReader) -> int:
        """Run one bounded sweep with a reader owned by the current caller.

        Returns
        -------
        int
            Number of committed targeted observations.

        Raises
        ------
        TypeError
            The stored snapshot does not contain a session list.
        """
        self._has_catalogue.clear()
        started_at = self.clock_monotonic()
        snapshot = await storage_call(self.store.snapshot())
        raw_sessions = snapshot.get("sessions")
        if not isinstance(raw_sessions, list):
            raise TypeError(_INVALID_SESSIONS)
        health = snapshot.get("collector")
        candidates = self._planner.take_next_page(
            candidate_projections(raw_sessions),
            activity_catalogue_rows(self._catalogue_sessions),
            disconnected=isinstance(health, dict)
            and health.get("state") == "disconnected",
            generation=generation,
        )
        if not candidates:
            log_sweep(0, SweepOutcomes(), started_at, self.clock_monotonic)
            return 0
        revision = self._catalogue_revision

        async def selected_reader(session_id: str, watermark: int) -> ReadOutcome:
            """Bind every selected read to the captured catalogue revision.

            Returns
            -------
            ReadOutcome
                One typed cached targeted read.
            """
            self._planner.note_attempt(session_id)
            return await reader.read_outcome(
                session_id, watermark, catalogue_revision=revision
            )

        idle_reader = self._read_idle_status or functools.partial(
            read_confirmed_idle_status,
            self.workspace,
            executable=self.executable,
            semaphore=self.semaphore,
        )
        context = _SweepContext(
            generation=generation,
            catalogue_revision=revision,
            reader=selected_reader,
            idle_reader=idle_reader,
        )
        reconciled = 0
        outcomes = SweepOutcomes()

        async def _refresh_one(candidate: StaleActiveCandidate) -> None:
            """Fetch and atomically commit one candidate's persisted snapshot."""
            nonlocal reconciled
            if await self._reconcile_candidate(candidate, context, outcomes):
                reconciled += 1

        await run_bounded_workers(
            candidates, _refresh_one, concurrency=STALE_ACTIVE_CONCURRENCY
        )
        log_sweep(len(candidates), outcomes, started_at, self.clock_monotonic)
        return reconciled

    async def _reconcile_candidate(
        self,
        candidate: StaleActiveCandidate,
        context: _SweepContext,
        outcomes: SweepOutcomes,
    ) -> bool:
        """Publish one synced result only while its catalogue revision is current.

        Returns
        -------
        bool
            Whether the targeted result committed fresh persisted evidence.
        """
        if context.catalogue_revision != self._catalogue_revision:
            outcomes.catalogue_changed += 1
            return False
        read = await context.reader(
            candidate.session_id, candidate.expected_activity_event_id
        )
        decision = classify_reconcile_read(read)
        if isinstance(decision, RejectedReconcileRead):
            outcomes.record_read_rejection(decision.reason)
            return False
        observed = decision.observed
        if candidate.catalogue_target is not None:
            if observed.state != candidate.catalogue_target:
                outcomes.rejected += 1
                return False
        elif observed.state in STALE_ACTIVE_STATES:
            is_idle = await context.idle_reader(candidate.session_id)
            observed = reconcile_idle_contradiction(
                observed, is_confirmed_idle=is_idle is True
            )
        async with self._publication_scope():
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
                reconcile_stale_observation(
                    self.store.enrichment,
                    envelope,
                    context.generation,
                    expected_activity_event_id=candidate.expected_activity_event_id,
                )
            )
            if cursor is None:
                outcomes.rejected += 1
            else:
                outcomes.committed += 1
            return cursor is not None

    async def _wait_for_refresh(self, delay: float) -> None:
        """Wake early if a catalogue arrived during a sweep or its pause.

        For example, a replacement page published during a slow read is
        already signalled when the scheduler starts its next wait.
        """
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(delay):
                await self._has_catalogue.wait()

    async def run_forever(
        self,
        generation_supplier: cabc.Callable[[], int],
    ) -> None:
        """Reconcile stale active sessions periodically until cancelled."""
        try:
            async with self._owned_reader() as reader:
                await self._has_catalogue.wait()
                scheduler = StaleActiveScheduler(
                    lambda: self._reconcile_once(generation_supplier(), reader),
                    self._sleep,
                )
                await scheduler.run()
        finally:
            self._catalogue_sessions = ()
            self._has_catalogue.clear()
