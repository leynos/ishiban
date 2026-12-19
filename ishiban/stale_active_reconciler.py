"""Bounded read-only reconciliation for stale active session projections.

For example, a session left ``running`` from an earlier generation is cleared
when an idle catalogue row and one verified persisted observation are confirmed
without a moved execution watermark. ``stale_active_candidates`` selects
candidates, ``stale_active_read`` classifies typed reads, and
``stale_active_diagnostics`` counts aggregate sweep outcomes. Planning,
publication fencing and the sweep share the catalogue revision captured before
selection; scheduling lives in ``stale_active_scheduler``. This module uses
only ``Store.workspace_id``, ``Store.snapshot`` and the guarded
``Store.reconcile_stale_observation`` write.
"""

import asyncio
import contextlib
import dataclasses as dc
import functools
import time
import typing as typ

from ishiban.enrichment_candidates import reconcile_idle_contradiction
from ishiban.lazy_activity import LazyActivity
from ishiban.live_background_probe import epoch_ms
from ishiban.runtime_evidence import STALE_ACTIVE_STATES
from ishiban.session_status import IdleStatusOutcome, read_confirmed_idle_status
from ishiban.stale_active_candidates import (
    MAX_STALE_ACTIVE_RECONCILES as MAX_STALE_ACTIVE_RECONCILES,
)
from ishiban.stale_active_candidates import (
    CandidatePlanner,
    IdleCatalogueRow,
    StaleActiveCandidate,
)
from ishiban.stale_active_candidates import (
    select_stale_active_candidates as select_stale_active_candidates,
)  # re-exported for tests that import it from this module
from ishiban.stale_active_diagnostics import SweepOutcomes, log_sweep
from ishiban.stale_active_read import (
    ReadOutcome,
    RejectedReconcileRead,
    classify_reconcile_read,
)
from ishiban.stale_active_scheduler import StaleActiveScheduler
from ishiban.storage.collector_boundary import storage_call
from ishiban.storage.projection_evidence import snapshot_candidate_projections
from ishiban.storage.stale_reconciliation import (
    ReconcileStamp,
    Rejected,
    build_reconcile_envelope,
)
from ishiban.task_ownership import run_bounded_workers

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.storage import Store

STALE_ACTIVE_CONCURRENCY = 2
type IdleStatusReader = cabc.Callable[[str], cabc.Awaitable[IdleStatusOutcome]]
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
    sleep: cabc.Callable[[float], cabc.Awaitable[None]] = asyncio.sleep


@dc.dataclass(frozen=True, slots=True)
class _SweepContext:
    """Carry one bounded sweep's reader and catalogue revision fence."""

    generation: int
    catalogue_revision: int
    reader: SessionReader
    idle_reader: IdleStatusReader


class StaleActiveReconciler:
    """Refresh stale active projections with bounded single-session observes.

    For example, this service queries ``lody session observe --json`` through
    ``LazyActivity`` and commits persisted evidence under the watermark guard.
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
        self._sleep = selected.sleep
        self._catalogue_sessions: tuple[IdleCatalogueRow, ...] = ()
        self._catalogue_revision = 0
        self._planner = CandidatePlanner()
        self._publication_lock = asyncio.Lock()
        self._publication_scope = selected.publication_scope or (
            lambda: self._publication_lock
        )
        self._has_catalogue = asyncio.Event()

    @property
    def publication_scope(
        self,
    ) -> cabc.Callable[[], contextlib.AbstractAsyncContextManager[None]]:
        """The exclusive scope the collector shares with native publication.

        Returns
        -------
        collections.abc.Callable
            A zero-argument async context manager; the collector passes the
            live sweeper's scope so both writers serialize on one lock.
        """
        return self._publication_scope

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

    def note_catalogue(self, sessions: cabc.Sequence[IdleCatalogueRow]) -> None:
        """Record the latest typed idle catalogue rows and wake reconciliation."""
        self._catalogue_sessions = tuple(sessions)
        self._catalogue_revision += 1
        self._has_catalogue.set()

    def invalidate_catalogue(self) -> None:
        """Reject results captured against a catalogue whose publish failed.

        A failed publication may leave earlier rows committed, so the rows this
        reconciler holds no longer reflect durable state. Advancing the revision
        without recording the rows makes every in-flight targeted read fail its
        revision fence, matching the native sweeper's own invalidation.
        """
        self._catalogue_sessions = ()
        self._catalogue_revision += 1

    @property
    def catalogue_revision(self) -> int:
        """The revision fence guarding the current catalogue rows.

        Returns
        -------
        int
            Monotonic catalogue revision advanced by ``note_catalogue``.
        """
        return self._catalogue_revision

    @contextlib.asynccontextmanager
    async def _owned_reader(self) -> cabc.AsyncIterator[TargetedReader]:
        """Close one generation-scoped reader on success or cancellation.

        Yields
        ------
        TargetedReader
            The reader owned by this entrypoint.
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
        """Run one bounded sweep with a caller-owned reader.

        Returns
        -------
        int
            Committed targeted observations.
        """
        started_at = self.clock_monotonic()
        outcomes = SweepOutcomes()
        candidates: list[StaleActiveCandidate] = []
        completed = False
        try:
            candidates = await self._advance_candidate_page(generation)
            reconciled = 0
            if candidates:
                reconciled = await self._run_candidates(
                    candidates, generation, reader, outcomes
                )
            completed = True
            return reconciled
        finally:
            # An aborted sweep must still record one aggregate summary, so a
            # failed pass is visible rather than silently missing from logs.
            outcomes.aborted = not completed
            log_sweep(len(candidates), outcomes, started_at, self.clock_monotonic)

    async def _advance_candidate_page(
        self, generation: int
    ) -> list[StaleActiveCandidate]:
        """Select the next bounded page and advance the planner's rotation.

        Returns
        -------
        list[StaleActiveCandidate]
            At most one page of stale candidates. The storage adapter raises
            ``TypeError`` when the snapshot sessions field is not a list.
        """
        snapshot = await storage_call(self.store.snapshot())
        return self._planner.advance_next_page(
            snapshot_candidate_projections(snapshot),
            self._catalogue_sessions,
            generation=generation,
        )

    async def _run_candidates(
        self,
        candidates: list[StaleActiveCandidate],
        generation: int,
        reader: TargetedReader,
        outcomes: SweepOutcomes,
    ) -> int:
        """Read and commit every candidate with a bounded fan-out.

        Returns
        -------
        int
            Number of committed targeted observations.
        """
        revision = self._catalogue_revision

        async def selected_reader(session_id: str, watermark: int) -> ReadOutcome:
            """Bind every selected read to the captured catalogue revision.

            Returns
            -------
            ReadOutcome
                One typed cached targeted read.
            """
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

        async def _refresh_one(candidate: StaleActiveCandidate) -> None:
            """Fetch and atomically commit one candidate's persisted snapshot."""
            nonlocal reconciled
            if await self._reconcile_candidate(candidate, context, outcomes):
                reconciled += 1

        await run_bounded_workers(
            candidates, _refresh_one, concurrency=STALE_ACTIVE_CONCURRENCY
        )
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
        read = await context.reader(
            candidate.session_id, candidate.expected_activity_event_id
        )
        decision = classify_reconcile_read(read)
        if isinstance(decision, RejectedReconcileRead):
            outcomes.record_read_rejection(decision.reason)
            return False
        observed = decision.observed
        if observed.state in STALE_ACTIVE_STATES:
            idle_outcome = await context.idle_reader(candidate.session_id)
            is_idle = idle_outcome.is_idle
            if is_idle is None:
                # An unavailable idle confirmation cannot prove the persisted
                # active state is stale. Skip without writing so a later sweep
                # can retry while the candidate remains eligible.
                return False
            observed = reconcile_idle_contradiction(observed, is_confirmed_idle=is_idle)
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
            result = await storage_call(
                self.store.reconcile_stale_observation(
                    envelope,
                    context.generation,
                    expected_activity_event_id=candidate.expected_activity_event_id,
                )
            )
            if isinstance(result, Rejected):
                outcomes.record_write_rejection(result.reason)
                return False
            outcomes.committed += 1
            return True

    async def run_forever(self, generation_supplier: cabc.Callable[[], int]) -> None:
        """Reconcile stale active sessions periodically until cancelled.

        The collector starts this through ``observed_task`` and reaps it on
        shutdown; cancellation here only clears the held catalogue snapshot.
        """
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
