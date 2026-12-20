"""Probe native Lody status for confirmed idle sessions and machine work.

This module owns the adapter side of native background detection:

- ``LiveBackgroundSweeper`` is the periodic sweep driver. ``ishiban.collector``
  constructs it, passes it the reconciled catalogue, and routes each status
  decision through its revision fence and guarded publication.
- Candidate policy lives in ``ishiban.background_policy``; this module
  translates ``DiscoveredSession`` rows into its domain-shaped
  ``LiveStatusCandidate`` values so no wire type crosses into the policy.
- ``ishiban.native_status_reader`` performs the bounded typed status read, and
  ``ishiban.native_sweep_batch`` runs the bounded probes and aggregate warning.
- Membership updates go through ``BackgroundTaskTracker`` in
  ``ishiban.background_state``.

For example, a partial catalogue publication invalidates the sweeper's cached
revision, so a status decision captured before that failure is rejected until a
complete publication refreshes the cache.
"""

import asyncio
import contextlib
import dataclasses as dc
import time
import typing as typ

import msgspec

from ishiban.background_policy import (
    LIVE_STATUS_RECENCY_WINDOW_MS,
    MAX_LIVE_STATUS_PROBES,
    LiveStatusCandidate,
    finite_timestamp,
    ordered_live_status_candidates,
    rotating_live_candidates,
    select_live_status_candidates,
)
from ishiban.background_state import (
    BackgroundTaskTracker,
    background_sources_for,
)
from ishiban.domain import NativeCommit, NativeUpdate
from ishiban.native_status_reader import (
    NativeStatusOutcome,
    decode_native_background_status,
    read_native_status_outcome,
)
from ishiban.native_sweep_batch import (
    LIVE_STATUS_CONCURRENCY,
    NativePublication,
    NativePublisher,
    NativeSweepBatch,
)
from ishiban.stale_active_candidates import IdleCatalogueRow

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.collector_publication import SweepPublication
    from ishiban.domain import CatalogueEntry
    from ishiban.observation import DiscoveredSession
    from ishiban.session_read_ports import PublishNative
    from ishiban.session_reads import SessionReads

    type SweepLoader = cabc.Callable[[], cabc.Awaitable[SweepPublication]]

__all__ = [
    "LIVE_STATUS_RECENCY_WINDOW_MS",
    "MAX_LIVE_STATUS_PROBES",
    "LiveBackgroundSweeper",
    "SweepRouting",
    "decode_native_background_status",
    "epoch_ms",
    "idle_catalogue_rows",
    "live_status_candidates",
    "read_native_status_outcome",
    "select_live_status_candidates",
]


def epoch_ms() -> int:
    """Return current UTC epoch milliseconds for recency window selection.

    Returns
    -------
    int
        Current wall-clock time in integer milliseconds.
    """
    return int(time.time() * 1000)


def _live_status_candidate(session: DiscoveredSession) -> LiveStatusCandidate:
    """Translate one wire session into its pure candidate facts.

    Returns
    -------
    LiveStatusCandidate
        Domain-shaped eligibility facts for native status probing.
    """
    status = session.status
    return LiveStatusCandidate(
        session_id=session.id,
        is_archived=session.is_archived,
        persisted_idle=status is None or status.type == "idle",
        last_activity_ms=finite_timestamp(session.last_message_at),
    )


def live_status_candidates(
    sessions: cabc.Sequence[DiscoveredSession],
) -> list[LiveStatusCandidate]:
    """Translate wire sessions into the domain-shaped candidate sequence.

    Returns
    -------
    list[LiveStatusCandidate]
        One candidate per session, preserving input order.
    """
    return [_live_status_candidate(session) for session in sessions]


def idle_catalogue_rows(
    sessions: cabc.Sequence[DiscoveredSession],
) -> list[IdleCatalogueRow]:
    """Translate wire sessions into domain-shaped idle selection rows.

    For example, a session whose catalogue status is ``running`` is omitted,
    and a non-finite recency collapses to zero.

    Returns
    -------
    list[IdleCatalogueRow]
        Idle identities with finite recency and archive facts.
    """
    return [
        IdleCatalogueRow(
            session_id=session.id,
            is_archived=session.is_archived,
            last_message_at=finite_timestamp(session.last_message_at) or 0.0,
        )
        for session in sessions
        if session.status is not None and session.status.type == "idle"
    ]


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class SweepRouting:
    """Classify every probe and keep publication separate from owner queries.

    For example, with ``owner_reads=None`` a peer cannot be probed or published.
    Only standalone primary probes omit routing. An ownership outage raises
    StorageUnavailableError before any provider is probed.
    """

    owner_reads: SessionReads | None
    owns_session: cabc.Callable[[str], cabc.Awaitable[bool]]
    publish_native: PublishNative


@dc.dataclass(eq=False, repr=False)
class LiveBackgroundSweeper:
    """Run bounded periodic live-status sweeps without blocking observation.

    For example, after each catalogue reconciliation, the sweeper probes recent
    idle sessions concurrently and persists only sessions whose background-work
    membership changed.
    """

    workspace: str
    executable: str
    tracker: BackgroundTaskTracker
    _: dc.KW_ONLY
    clock_ms: cabc.Callable[[], int] = epoch_ms
    routing: typ.Final[SweepRouting | None] = None

    @property
    def owner_reads(self) -> SessionReads | None:
        """Expose only owner queries to catalogue discovery and task selection."""
        return self.routing.owner_reads if self.routing is not None else None

    def __post_init__(self) -> None:
        """Use a private budget for standalone probes without a durable basis."""
        self._publication_lock = asyncio.Lock()
        self._candidates: tuple[LiveStatusCandidate, ...] = ()
        self._entries: dict[str, CatalogueEntry] = {}
        self._catalogue_revision = 0
        self._rotation_index = 0
        self._has_catalogue = asyncio.Event()
        self.semaphore = (
            self.owner_reads.semaphore
            if self.owner_reads
            else asyncio.Semaphore(LIVE_STATUS_CONCURRENCY)
        )

    @property
    def catalogue_revision(self) -> int:
        """Fence native decisions across complete, partial and failed publications."""
        return self._catalogue_revision

    def note_catalogue(
        self,
        sessions: cabc.Sequence[DiscoveredSession],
        entries: cabc.Mapping[str, CatalogueEntry],
    ) -> None:
        """Record the latest reconciled catalogue snapshot and wake sweeping."""
        self._candidates = tuple(live_status_candidates(sessions))
        self.tracker.reconcile_native(entries)
        self._entries = dict(entries)
        self._catalogue_revision += 1
        self._has_catalogue.set()

    @contextlib.asynccontextmanager
    async def publication_scope(self) -> cabc.AsyncIterator[None]:
        """Serialize catalogue and targeted writes with native publication.

        Yields
        ------
        None
            Exclusive publication ownership until the caller exits.
        """
        async with self._publication_lock:
            yield

    async def publish_catalogue(
        self,
        load: SweepLoader,
        *,
        after_publish: cabc.Callable[[SweepPublication], None] | None = None,
        after_failure: cabc.Callable[[], None] | None = None,
    ) -> None:
        """Publish all catalogue revisions before releasing one shared fence.

        Loading peers or retained facts can fail before the first write.
        Later failures may leave earlier rows committed. Publish membership
        only on success and invalidate cached decisions on either failure.
        ``after_failure`` lets a collaborator with its own revision fence, such
        as the stale-active reconciler, invalidate in lockstep.
        """
        async with self.publication_scope():
            try:
                # A native commit can land until we take the lock. Load peers
                # here so the schedule includes their latest membership.
                schedule = await load()
                entries = await schedule.publish_members()
            except BaseException:
                self._invalidate_catalogue()
                if after_failure is not None:
                    after_failure()
                raise
            self.note_catalogue(schedule.sessions, entries)
            self.tracker.update(schedule.publication.proposed)
            if after_publish is not None:
                after_publish(schedule)

    def exclude_partial(self, touched: frozenset[str]) -> None:
        """Fence native decisions before publishing a partial page under lock.

        For example, a partial update for A retains the last complete entry
        for B. Only a complete refresh can readmit A to native sweeps.
        """
        self._catalogue_revision += 1
        self._candidates = tuple(
            row for row in self._candidates if row.session_id not in touched
        )
        for session_id in touched:
            self._entries.pop(session_id, None)

    def _invalidate_catalogue(self) -> None:
        """Reject cached candidates until a complete publication refreshes them."""
        self._candidates = ()
        self._entries = {}
        self._catalogue_revision += 1

    def is_current_metadata(self, candidate: CatalogueEntry) -> bool:
        """Check a native update against the latest reconciled base metadata.

        Returns
        -------
        bool
            Whether non-background fields still match the current entry.
        """
        current = self._entries.get(candidate.session_id)
        if current is None:
            return False
        return (
            msgspec.structs.replace(
                candidate,
                has_background_task=current.has_background_task,
                background_task_sources=current.background_task_sources,
            )
            == current
        )

    async def publish_native_status(
        self,
        decision: NativePublication,
        persist_entry: NativePublisher,
    ) -> bool:
        """Commit native membership only against the captured catalogue revision.

        Returns
        -------
        bool
            Whether one current membership change reached storage.
        """
        async with self.publication_scope():
            if decision.expected_revision != self._catalogue_revision:
                return False
            return await self._apply_status(decision, persist_entry)

    async def sweep_once(
        self,
        persist_entry: NativePublisher,
        *,
        read_status: cabc.Callable[
            [str, str, str], cabc.Awaitable[NativeStatusOutcome | bool | None]
        ] = read_native_status_outcome,
    ) -> int:
        """Probe current candidates with bounded concurrency and persist diffs.

        The default reader returns typed ``NativeStatusOutcome`` values. Injected
        readers may return the legacy ``bool | None`` shape; the sweep adapter
        normalizes ``True`` and ``False`` to typed status outcomes and ``None``
        to an unavailable outcome before processing results.

        Returns
        -------
        int
            Number of session projections updated during this sweep.
        """
        stages = {
            session_id: entry.stage for session_id, entry in self._entries.items()
        }
        ordered_candidates = ordered_live_status_candidates(
            self._candidates,
            stages=stages,
            tracked_active=self.tracker.native_background_sessions,
            now_ms=self.clock_ms(),
        )
        candidates, self._rotation_index = rotating_live_candidates(
            ordered_candidates, self._rotation_index
        )
        if not candidates:
            return 0
        return await NativeSweepBatch(
            self, persist_entry, read_status, self._catalogue_revision
        ).run(candidates)

    async def _apply_status(
        self,
        decision: NativePublication,
        persist_entry: NativePublisher,
    ) -> bool:
        """Apply one verified native result while publication owns the lock.

        ``publish_native_status`` is this method's only caller. It holds the
        catalogue revision fence and serializes the write with catalogue rows.

        Returns
        -------
        bool
            ``True`` when the session's tracked state changed and was persisted.
        """
        session_id, is_active = decision.session_id, decision.is_active
        was_active = session_id in self.tracker.native_background_sessions
        # A peer publishes metadata independently of the collector tracker.
        if not decision.is_peer and is_active == was_active:
            return False
        entry = self._entries.get(session_id)
        if entry is None:
            return False
        next_native = (
            self.tracker.native_background_sessions | {session_id}
            if is_active
            else self.tracker.native_background_sessions - {session_id}
        )
        sources = background_sources_for(
            session_id,
            automation_sessions=self.tracker.automation_sessions,
            schedule_sessions=self.tracker.schedule_sessions,
            native_background_sessions=next_native,
        )
        refreshed = msgspec.structs.replace(
            entry,
            has_background_task=bool(sources),
            background_task_sources=sources,
        )
        was_persisted = await persist_entry(NativeUpdate(refreshed, decision.basis))
        if was_persisted is False or self._entries.get(session_id) is not entry:
            return False
        self.tracker.update_native_background(session_id, is_active=is_active)
        if isinstance(was_persisted, NativeCommit):
            self._entries[session_id] = was_persisted.entry
            return was_persisted.changed
        self._entries[session_id] = refreshed
        return True

    async def wait_for_catalogue(self) -> None:
        """Wait until a reconciled catalogue makes a sweep meaningful."""
        await self._has_catalogue.wait()
