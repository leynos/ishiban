"""Clear a stale active session by reading its persisted state from Lody.

A session can stay marked active after its generation ends. ``ishiban.quiet_polls``
picks one such session at a time. ``reconcile_session`` confirms that it is
still stale, reads it through a ``TargetedReader`` and commits a verified
result through the guarded store.

A newer catalogue refuses a result twice: before its read starts and again
inside the publication scope.
"""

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
    StaleActiveCandidate,
    stale_active_candidate,
)
from ishiban.stale_active_diagnostics import SweepOutcomes, log_sweep
from ishiban.stale_active_read import (
    ReadOutcome,
    RejectedReconcileRead,
    UnavailableRead,
    classify_reconcile_read,
)
from ishiban.storage.collector_boundary import storage_call
from ishiban.storage.enrichment_writer import WatermarkObservation
from ishiban.storage.projection_evidence import candidate_projections
from ishiban.storage.stale_reconciliation import (
    Rejected,
    build_reconcile_envelope,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.domain import IdleStatusReader
    from ishiban.stale_active_read import TargetedReader
    from ishiban.storage import Store

STALE_ACTIVE_CONCURRENCY = 2
type ReaderFactory = cabc.Callable[[], TargetedReader]
type SessionReader = cabc.Callable[[str, int], cabc.Awaitable[ReadOutcome]]


@dc.dataclass(frozen=True, slots=True)
class StaleActiveOptions:
    """Bundle reconciler clock, reader and publication dependencies."""

    executable: str = "lody"
    clock_ms: cabc.Callable[[], int] = epoch_ms
    clock_monotonic: cabc.Callable[[], float] = time.monotonic
    publication_scope: (
        cabc.Callable[[], contextlib.AbstractAsyncContextManager[None]] | None
    ) = None
    reader_factory: ReaderFactory | None = None
    read_idle_status: IdleStatusReader | None = None
    semaphore: asyncio.Semaphore | None = None


@dc.dataclass(frozen=True, slots=True)
class _SweepContext:
    """Carry one read's reader and catalogue revision fence."""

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
        self._idle_ids: frozenset[str] = frozenset()
        self._catalogue_revision = 0
        self._publication_lock = asyncio.Lock()
        self._publication_scope = selected.publication_scope or (
            lambda: self._publication_lock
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

    @property
    def idle_ids(self) -> frozenset[str]:
        """Sessions that the current catalogue reports idle.

        Returns
        -------
        frozenset[str]
            Empty until a complete catalogue arrives.
        """
        return self._idle_ids

    def note_catalogue(self, idle_ids: frozenset[str]) -> None:
        """Record which sessions the latest complete catalogue reports idle."""
        self._idle_ids = idle_ids
        self._catalogue_revision += 1

    def invalidate_catalogue(self) -> None:
        """Fence all candidates after an interrupted full publication."""
        self._idle_ids = frozenset()
        self._catalogue_revision += 1

    def invalidate_sessions(self, touched: frozenset[str]) -> None:
        """Fence touched candidates. For example, a partial page for A retains B."""
        self._idle_ids -= touched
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
    async def owned_reader(self) -> cabc.AsyncIterator[TargetedReader]:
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

    async def reconcile_session(
        self, session_id: str, generation: int, *, reader: TargetedReader
    ) -> bool:
        """Refresh one session if it still contradicts the catalogue.

        The caller owns ``reader`` for its generation. See ``owned_reader``.

        Returns
        -------
        bool
            Whether fresh persisted evidence reached the journal.
        """
        started_at = self.clock_monotonic()
        outcomes = SweepOutcomes()
        candidate: StaleActiveCandidate | None = None
        completed = False
        try:
            context = self._context(generation, reader)
            candidate = await self._candidate(session_id, generation)
            has_committed = candidate is not None and await self._reconcile_candidate(
                candidate, context, outcomes
            )
            completed = True
            return has_committed
        finally:
            # Count aborted reads so failed passes stay visible.
            outcomes.aborted = not completed
            log_sweep(
                int(candidate is not None), outcomes, started_at, self.clock_monotonic
            )

    async def _candidate(
        self, session_id: str, generation: int
    ) -> StaleActiveCandidate | None:
        """Read the session's stored evidence again just before its targeted read.

        Returns
        -------
        StaleActiveCandidate or None
            None once the catalogue or the observer has resolved the session.
        """
        if session_id not in self._idle_ids:
            return None
        row = await storage_call(self.store.session_projection(session_id))
        found = candidate_projections([row])
        return (
            stale_active_candidate(found[0], generation=generation) if found else None
        )

    def _context(self, generation: int, reader: TargetedReader) -> _SweepContext:
        """Capture the revision that fences one targeted read.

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
            # A later poll may confirm this still-active session is idle.
            return False
        async with self._publication_scope():
            if context.catalogue_revision != self._catalogue_revision:
                outcomes.catalogue_changed += 1
                return False
            envelope = build_reconcile_envelope(
                self.store.workspace_id,
                reconciled,
                ReconcileStamp(context.generation, watermark, self.clock_ms()),
            )
            result = await storage_call(
                self.store.reconcile_stale_observation(
                    WatermarkObservation(envelope, context.generation, watermark, fence)
                )
            )
            is_rejected = isinstance(result, Rejected)
            if is_rejected:
                outcomes.record_write_rejection(result.reason)
            else:
                outcomes.committed += 1
            return not is_rejected
