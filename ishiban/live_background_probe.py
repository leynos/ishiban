"""Fence native background status against catalogue publication.

``LiveBackgroundSweeper`` keeps the entries of the last complete catalogue and
the lock that serializes every catalogue and targeted write. ``probe`` reads
one session through ``ishiban.native_probe`` and commits its status only while
the captured catalogue revision is current. ``ishiban.quiet_polls`` decides
when to call it. Membership updates go through ``BackgroundTaskTracker`` in
``ishiban.background_state``.

For example, a partial catalogue publication invalidates the cached revision,
so a status decision captured before that failure is rejected until a complete
publication refreshes the cache.
"""

import asyncio
import contextlib
import dataclasses as dc
import time
import typing as typ

import msgspec

from ishiban.background_state import (
    BackgroundTaskTracker,
    background_sources_for,
)
from ishiban.domain import NativeCommit, NativeUpdate
from ishiban.native_probe import (
    LIVE_STATUS_CONCURRENCY,
    NativeProbe,
    NativePublication,
    NativePublisher,
)
from ishiban.native_status_reader import (
    decode_native_background_status,
    read_native_status_outcome,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.collector_publication import SweepPublication
    from ishiban.domain import CatalogueEntry
    from ishiban.native_probe import StatusReader
    from ishiban.observation import DiscoveredSession
    from ishiban.session_read_ports import PublishNative
    from ishiban.session_reads import SessionReads

    type SweepLoader = cabc.Callable[[], cabc.Awaitable[SweepPublication]]

__all__ = [
    "LiveBackgroundSweeper",
    "SweepRouting",
    "decode_native_background_status",
    "epoch_ms",
    "idle_session_ids",
    "read_native_status_outcome",
]


def epoch_ms() -> int:
    """Return current UTC epoch milliseconds for recency window selection.

    Returns
    -------
    int
        Current wall-clock time in integer milliseconds.
    """
    return int(time.time() * 1000)


def idle_session_ids(sessions: cabc.Iterable[DiscoveredSession]) -> frozenset[str]:
    """Collect the sessions that the catalogue explicitly reports idle.

    For example, a session without a status is omitted.

    Returns
    -------
    frozenset[str]
        IDs whose stored active state would contradict the catalogue.
    """
    return frozenset(
        session.id
        for session in sessions
        if session.status is not None and session.status.type == "idle"
    )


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
    """Probe one session at a time without letting it cross a publication.

    For example, a status read that started before a catalogue refresh cannot
    commit after it.
    """

    workspace: str
    executable: str
    tracker: BackgroundTaskTracker
    _: dc.KW_ONLY
    routing: typ.Final[SweepRouting | None] = None

    @property
    def _owner_reads(self) -> SessionReads | None:
        """Keep permit-bearing readers inside the native probe."""
        return self.routing.owner_reads if self.routing is not None else None

    async def sweep_entries(self) -> list[CatalogueEntry]:
        """Load only the peer entries needed for catalogue publication.

        Returns
        -------
        list[CatalogueEntry]
            For example, a standalone probe has no peer entries.
        """
        reads = self._owner_reads
        if reads is None or not reads.providers:
            return []
        return await reads.queries.sweep_entries(frozenset(reads.providers))

    def __post_init__(self) -> None:
        """Use a private budget for standalone probes without a durable basis."""
        self._publication_lock = asyncio.Lock()
        self._entries: dict[str, CatalogueEntry] = {}
        self._catalogue_revision = 0
        self._has_catalogue = asyncio.Event()
        self.semaphore = (
            self._owner_reads.semaphore
            if self._owner_reads
            else asyncio.Semaphore(LIVE_STATUS_CONCURRENCY)
        )

    @property
    def catalogue_revision(self) -> int:
        """Fence native decisions across complete, partial and failed publications."""
        return self._catalogue_revision

    @property
    def published_ids(self) -> frozenset[str]:
        """Sessions whose current catalogue entry can accept a native status.

        Returns
        -------
        frozenset[str]
            For example, a row touched by a partial page is absent until the
            next complete refresh.
        """
        return frozenset(self._entries)

    def note_catalogue(self, entries: cabc.Mapping[str, CatalogueEntry]) -> None:
        """Record the latest reconciled catalogue snapshot and wake polling."""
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
            self.note_catalogue(entries)
            self.tracker.update(schedule.publication.proposed)
            if after_publish is not None:
                after_publish(schedule)

    def exclude_partial(self, touched: frozenset[str]) -> None:
        """Fence native decisions before publishing a partial page under lock.

        For example, a partial update for A retains the last complete entry
        for B. Only a complete refresh can readmit A to native probes.
        """
        self._catalogue_revision += 1
        for session_id in touched:
            self._entries.pop(session_id, None)

    def _invalidate_catalogue(self) -> None:
        """Reject cached entries until a complete publication refreshes them."""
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

    async def probe(
        self,
        session_id: str,
        persist_entry: NativePublisher,
        *,
        owner_reads: SessionReads | None = None,
        read_status: StatusReader = read_native_status_outcome,
    ) -> bool:
        """Read one session's native status and commit a changed membership.

        Use this generation's owner reads or the standalone sweeper routing.

        Returns
        -------
        bool
            Whether the session's stored membership changed.
        """
        return await NativeProbe(
            self,
            persist_entry,
            read_status,
            self._catalogue_revision,
            owner_reads=owner_reads or self._owner_reads,
        ).run(session_id)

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
        """Wait until a reconciled catalogue makes a poll meaningful."""
        await self._has_catalogue.wait()
