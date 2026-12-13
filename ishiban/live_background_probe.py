"""Probe native Lody status for confirmed idle sessions and machine work.

``LiveBackgroundSweeper`` drives periodic sweeps. The collector constructs it
and supplies the reconciled catalogue. Candidate selection comes from
``ishiban.background_policy``. The bounded batch reads typed status outcomes,
then membership updates pass through ``BackgroundTaskTracker`` in
``ishiban.background_state``.
"""

import asyncio
import time
import typing as typ

import msgspec

from ishiban.background_policy import (
    LIVE_STATUS_RECENCY_WINDOW_MS,
    MAX_LIVE_STATUS_PROBES,
    ordered_live_status_candidates,
    rotating_live_candidates,
    select_live_status_candidates,
)
from ishiban.background_state import BackgroundTaskTracker, background_sources_for
from ishiban.native_status_reader import (
    NativeStatusOutcome,
    decode_native_background_status,
    read_native_background_status,
    read_native_status_outcome,
)
from ishiban.native_sweep_batch import NativePublication, _NativeSweepBatch

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.domain import CatalogueEntry
    from ishiban.protocol import RawSession

__all__ = [
    "LIVE_STATUS_RECENCY_WINDOW_MS",
    "MAX_LIVE_STATUS_PROBES",
    "LiveBackgroundSweeper",
    "decode_native_background_status",
    "read_native_background_status",
    "select_live_status_candidates",
]


def _epoch_ms() -> int:
    """Return current UTC epoch milliseconds for recency window selection.

    Returns
    -------
    int
        Current wall-clock time in integer milliseconds.
    """
    return int(time.time() * 1000)


class LiveBackgroundSweeper:
    """Run bounded periodic live-status sweeps without blocking observation.

    For example, after each catalogue reconciliation, the sweeper probes recent
    idle sessions concurrently and persists only sessions whose background-work
    membership changed.
    """

    def __init__(
        self,
        workspace: str,
        executable: str,
        tracker: BackgroundTaskTracker,
        *,
        clock_ms: cabc.Callable[[], int] = _epoch_ms,
    ) -> None:
        """Bind workspace, CLI executable, shared tracker, and recency clock."""
        self.workspace = workspace
        self.executable = executable
        self.tracker = tracker
        self.clock_ms = clock_ms
        self._publication_lock = asyncio.Lock()
        self._sessions: tuple[RawSession, ...] = ()
        self._entries: dict[str, CatalogueEntry] = {}
        self._catalogue_revision = 0
        self._rotation_index = 0
        self._has_catalogue = asyncio.Event()

    def note_catalogue(
        self,
        sessions: cabc.Sequence[RawSession],
        entries: cabc.Mapping[str, CatalogueEntry],
    ) -> None:
        """Record the latest reconciled catalogue snapshot and wake sweeping."""
        self._sessions = tuple(sessions)
        self._entries = dict(entries)
        self._catalogue_revision += 1
        self._has_catalogue.set()

    async def publish_catalogue(
        self,
        sessions: cabc.Sequence[RawSession],
        publish_entries: cabc.Callable[
            [], cabc.Awaitable[cabc.Mapping[str, CatalogueEntry]]
        ],
    ) -> None:
        """Publish catalogue rows and the matching sweep snapshot under one lock."""
        async with self._publication_lock:
            entries = await publish_entries()
            self.note_catalogue(sessions, entries)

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
        persist_entry: cabc.Callable[[CatalogueEntry], cabc.Awaitable[object]],
    ) -> bool:
        """Commit native membership only against the captured catalogue revision.

        Returns
        -------
        bool
            Whether one current membership change reached storage.
        """
        async with self._publication_lock:
            if decision.expected_revision != self._catalogue_revision:
                return False
            return await self._apply_status(
                decision.session_id, persist_entry, is_active=decision.is_active
            )

    async def sweep_once(
        self,
        persist_entry: cabc.Callable[[CatalogueEntry], cabc.Awaitable[object]],
        *,
        read_status: cabc.Callable[
            [str, str, str], cabc.Awaitable[NativeStatusOutcome | bool | None]
        ] = (read_native_status_outcome),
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
            self._sessions,
            stages=stages,
            tracked_active=self.tracker.native_background_sessions,
            now_ms=self.clock_ms(),
        )
        candidates, self._rotation_index = rotating_live_candidates(
            ordered_candidates, self._rotation_index
        )
        if not candidates:
            return 0
        return await _NativeSweepBatch(
            self, persist_entry, read_status, self._catalogue_revision
        ).run(candidates)

    async def _apply_status(
        self,
        session_id: str,
        persist_entry: cabc.Callable[[CatalogueEntry], cabc.Awaitable[object]],
        *,
        is_active: bool,
    ) -> bool:
        """Apply one verified native result while publication owns the lock.

        ``publish_native_status`` is this method's only caller. It holds the
        catalogue revision fence and serializes the write with catalogue rows.

        Returns
        -------
        bool
            ``True`` when the session's tracked state changed and was persisted.
        """
        was_active = session_id in self.tracker.native_background_sessions
        if is_active == was_active:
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
        was_persisted = await persist_entry(refreshed)
        if was_persisted is False or self._entries.get(session_id) is not entry:
            return False
        self.tracker.update_native_background(session_id, is_active=is_active)
        self._entries[session_id] = refreshed
        return True

    async def wait_for_catalogue(self) -> None:
        """Wait until a reconciled catalogue makes a sweep meaningful."""
        await self._has_catalogue.wait()
