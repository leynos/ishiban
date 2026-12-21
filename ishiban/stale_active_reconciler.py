"""Fence stale session reads by source, catalogue revision and execution watermark."""

import asyncio
import contextlib
import dataclasses as dc
import functools
import time
import typing as typ

from ishiban.enrichment_envelopes import ReconcileStamp
from ishiban.enrichment_idle import IdleContradictionPolicy
from ishiban.lazy_activity import LazyActivity
from ishiban.live_background_probe import epoch_ms
from ishiban.session_registry import belongs_to_legacy
from ishiban.session_status import read_confirmed_idle_status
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
    UnavailableRead,
    classify_reconcile_read,
)
from ishiban.stale_active_scheduler import StaleActiveScheduler, wait_for_event
from ishiban.storage.collector_boundary import storage_call
from ishiban.storage.enrichment_writer import WatermarkObservation
from ishiban.storage.projection_evidence import snapshot_candidate_projections
from ishiban.storage.stale_reconciliation import (
    Rejected,
    build_reconcile_envelope,
)
from ishiban.task_ownership import run_bounded_workers

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.domain import IdleStatusReader
    from ishiban.storage import Store

STALE_ACTIVE_CONCURRENCY = 2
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
class _SweepContext:
    """Carry one bounded sweep's reader and catalogue revision fence."""

    generation: int
    catalogue_revision: int
    reader: SessionReader
    idle_policy: IdleContradictionPolicy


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
        self._catalogue_sessions: tuple[IdleCatalogueRow, ...] = ()
        self._catalogue_revision = 0
        self._planner = CandidatePlanner()
        self._publication_lock = asyncio.Lock()
        self._publication_scope = selected.publication_scope or (
            lambda: self._publication_lock
        )
        self._has_catalogue = asyncio.Event()
        self._sleep = selected.sleep or functools.partial(
            wait_for_event, self._has_catalogue
        )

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
        """Fence all candidates after an interrupted full publication."""
        self._catalogue_sessions = ()
        self._catalogue_revision += 1

    def invalidate_sessions(self, touched: frozenset[str]) -> None:
        """Fence touched candidates. For example, a partial page for A retains B."""
        self._catalogue_sessions = tuple(
            row for row in self._catalogue_sessions if row.session_id not in touched
        )
        self._catalogue_revision += 1

    @property
    def catalogue_revision(self) -> int:
        """The revision fence guarding the current catalogue rows.

        Returns
        -------
        int
            The revision after the last publication or invalidation.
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
        self._has_catalogue.clear()
        started_at = self.clock_monotonic()
        outcomes = SweepOutcomes()
        candidates: list[StaleActiveCandidate] = []
        completed = False
        try:
            candidates = await self._advance_candidate_page(generation)
            reconciled = 0
            if candidates:
                reconciled = await self._run_candidates(
                    candidates, self._context(generation, reader), outcomes
                )
            completed = True
            return reconciled
        finally:
            # Count aborted sweeps so failed passes stay visible.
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

    def _context(self, generation: int, reader: TargetedReader) -> _SweepContext:
        """Capture the revision shared by all reads in one sweep.

        Returns
        -------
        _SweepContext
            A fenced reader and the idle confirmation policy.
        """
        revision = self._catalogue_revision

        async def selected_reader(session_id: str, watermark: int) -> ReadOutcome:
            """Bind every selected read to the captured catalogue revision.

            Returns
            -------
            ReadOutcome
                One typed cached targeted read.
            """
            if not await belongs_to_legacy(
                self.store.registry.owner, self.store.workspace_id, session_id
            ):
                return UnavailableRead()
            return await reader.read_outcome(
                session_id, watermark, catalogue_revision=revision
            )

        idle_reader = self._read_idle_status or functools.partial(
            read_confirmed_idle_status,
            self.workspace,
            executable=self.executable,
            semaphore=self.semaphore,
        )
        return _SweepContext(
            generation=generation,
            catalogue_revision=revision,
            reader=selected_reader,
            idle_policy=IdleContradictionPolicy(idle_reader),
        )

    async def _run_candidates(
        self, page: list[StaleActiveCandidate], scope: _SweepContext, log: SweepOutcomes
    ) -> int:
        """Run bounded reads for one catalogue revision.

        Returns
        -------
        int
            Number of committed updates.
        """
        reconciled = 0

        async def _refresh_one(candidate: StaleActiveCandidate) -> None:
            """Fetch and atomically commit one candidate's persisted snapshot."""
            nonlocal reconciled
            if await self._reconcile_candidate(candidate, scope, log):
                reconciled += 1

        await run_bounded_workers(
            page, _refresh_one, concurrency=STALE_ACTIVE_CONCURRENCY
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
        if context.catalogue_revision != self._catalogue_revision:
            outcomes.catalogue_changed += 1
            return False
        watermark = candidate.expected_activity_event_id
        fence = candidate.expected_enrichment_fence_id
        read = await context.reader(candidate.session_id, fence)
        decision = classify_reconcile_read(read)
        if isinstance(decision, RejectedReconcileRead):
            outcomes.record_read_rejection(decision.reason)
            return False
        if decision.observed.session_id != candidate.session_id:
            return False
        reconciled = await context.idle_policy.resolve_active(
            candidate.session_id, decision.observed
        )
        if reconciled is None:
            # A later sweep may confirm this still-active session is idle.
            return False
        observed = reconciled
        async with self._publication_scope():
            if context.catalogue_revision != self._catalogue_revision:
                outcomes.catalogue_changed += 1
                return False
            envelope = build_reconcile_envelope(
                self.store.workspace_id,
                observed,
                ReconcileStamp(
                    generation=context.generation,
                    expected_activity_event_id=watermark,
                    observed_at=self.clock_ms(),
                ),
            )
            observation = WatermarkObservation(
                envelope, context.generation, watermark, fence
            )
            result = await storage_call(
                self.store.reconcile_stale_observation(observation)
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
