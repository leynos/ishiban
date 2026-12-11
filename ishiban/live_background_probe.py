"""Bounded read-only live-status probes for idle native background work.

For example, when a remote Lody daemon holds active session presence for
out-of-turn background work after a turn finishes, ``lody session status``
reports ``status.type == "idle"`` with ``activeTurn`` absent and
``liveStatus == {"state": "running", "source": "machine"}``.
"""

import asyncio
import logging
import math
import time
import typing as typ

import msgspec
from sqlalchemy.exc import OperationalError

from ishiban.background_tasks import BackgroundTaskTracker, background_sources_for
from ishiban.session_status import (
    LIVE_STATUS_DEADLINE_SECONDS as LIVE_STATUS_DEADLINE_SECONDS,
)
from ishiban.session_status import (
    LIVE_STATUS_MAX_BYTES as LIVE_STATUS_MAX_BYTES,
)
from ishiban.session_status import (
    decode_native_background_status as decode_native_background_status,
)
from ishiban.session_status import (
    read_native_background_status as read_native_background_status,
)
from ishiban.task_ownership import run_bounded_workers

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.domain import CatalogueEntry
    from ishiban.protocol import RawSession

LOGGER = logging.getLogger(__name__)

LIVE_STATUS_RECENCY_WINDOW_MS = 24 * 60 * 60 * 1000
MAX_LIVE_STATUS_PROBES = 64
LIVE_STATUS_CONCURRENCY = 2
LIVE_STATUS_SWEEP_INTERVAL_SECONDS = 90.0
TERMINAL_STAGES = frozenset({"merged", "closed"})


def finite_timestamp(value: int | float | None) -> float | None:
    """Normalize a JSON numeric millisecond timestamp, rejecting non-finite values.

    Returns
    -------
    float or None
        Finite numeric timestamp, or ``None`` when absent or non-finite.
    """
    if value is None or not math.isfinite(value):
        return None
    return float(value)


def _is_live_status_candidate(
    session: RawSession,
    *,
    stage: str | None,
    tracked_active: frozenset[str],
    cutoff_ms: int,
) -> bool:
    """Check whether one catalogue session qualifies for live-status probing.

    Returns
    -------
    bool
        ``True`` when the session is unarchived, non-terminal, persisted idle,
        and either recently active or already marked with native background work.
    """
    if session.is_archived or stage in TERMINAL_STAGES:
        return False
    if session.status is not None and session.status.type != "idle":
        return False
    if session.id in tracked_active:
        return True
    last_msg = finite_timestamp(session.last_message_at)
    return last_msg is not None and last_msg >= cutoff_ms


def select_live_status_candidates(
    sessions: cabc.Sequence[RawSession],
    *,
    stages: cabc.Mapping[str, str],
    tracked_active: frozenset[str],
    now_ms: int,
) -> list[str]:
    """Select bounded recent idle candidates, prioritizing active holds first.

    Returns
    -------
    list[str]
        At most ``MAX_LIVE_STATUS_PROBES`` session IDs ordered with currently
        active native-background holds first, then most recent messages first.
    """
    cutoff_ms = now_ms - LIVE_STATUS_RECENCY_WINDOW_MS
    eligible = [
        session
        for session in sessions
        if _is_live_status_candidate(
            session,
            stage=stages.get(session.id),
            tracked_active=tracked_active,
            cutoff_ms=cutoff_ms,
        )
    ]
    eligible.sort(
        key=lambda session: (
            0 if session.id in tracked_active else 1,
            -(finite_timestamp(session.last_message_at) or 0.0),
            session.id,
        )
    )
    return [session.id for session in eligible[:MAX_LIVE_STATUS_PROBES]]


def epoch_ms() -> int:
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
        clock_ms: cabc.Callable[[], int] = epoch_ms,
    ) -> None:
        """Bind workspace, CLI executable, shared tracker, and recency clock."""
        self.workspace = workspace
        self.executable = executable
        self.tracker = tracker
        self.clock_ms = clock_ms
        self._sessions: tuple[RawSession, ...] = ()
        self._entries: dict[str, CatalogueEntry] = {}
        self._has_catalogue = asyncio.Event()
        self.semaphore = asyncio.Semaphore(LIVE_STATUS_CONCURRENCY)

    def note_catalogue(
        self,
        sessions: cabc.Sequence[RawSession],
        entries: cabc.Mapping[str, CatalogueEntry],
    ) -> None:
        """Record the latest reconciled catalogue snapshot and wake sweeping."""
        self._sessions = tuple(sessions)
        self._entries = dict(entries)
        self._has_catalogue.set()

    async def sweep_once(
        self,
        persist_entry: cabc.Callable[[CatalogueEntry], cabc.Awaitable[object]],
        *,
        read_status: cabc.Callable[[str, str, str], cabc.Awaitable[bool | None]] = (
            read_native_background_status
        ),
    ) -> int:
        """Probe current candidates with bounded concurrency and persist diffs.

        Returns
        -------
        int
            Number of session projections updated during this sweep.
        """
        stages = {
            session_id: entry.stage for session_id, entry in self._entries.items()
        }
        candidates = select_live_status_candidates(
            self._sessions,
            stages=stages,
            tracked_active=self.tracker.native_background_sessions,
            now_ms=self.clock_ms(),
        )
        if not candidates:
            return 0
        semaphore = self.semaphore
        updated = 0

        async def _probe_one(session_id: str) -> None:
            """Probe one candidate under the concurrency bound and persist diffs."""
            nonlocal updated
            async with semaphore:
                status = await read_status(self.workspace, session_id, self.executable)
            if status is None:
                return
            if await self._apply_status(session_id, persist_entry, is_active=status):
                updated += 1

        await run_bounded_workers(
            candidates, _probe_one, concurrency=LIVE_STATUS_CONCURRENCY
        )
        return updated

    async def _apply_status(
        self,
        session_id: str,
        persist_entry: cabc.Callable[[CatalogueEntry], cabc.Awaitable[object]],
        *,
        is_active: bool,
    ) -> bool:
        """Persist one native-background change atomically before updating state.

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
        await persist_entry(refreshed)
        self.tracker.update_native_background(session_id, is_active=is_active)
        self._entries[session_id] = refreshed
        return True

    async def run_forever(
        self,
        persist_entry: cabc.Callable[[CatalogueEntry], cabc.Awaitable[object]],
    ) -> None:
        """Sweep continuously after catalogue readiness until cancelled."""
        await self._has_catalogue.wait()
        while True:
            try:
                await self.sweep_once(persist_entry)
            except OperationalError:
                LOGGER.warning(
                    "Live background sweep storage unavailable; retrying later."
                )
            await asyncio.sleep(LIVE_STATUS_SWEEP_INTERVAL_SECONDS)
