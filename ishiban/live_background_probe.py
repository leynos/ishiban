"""Probe bounded native work on confirmed idle sessions without active turns.

For example, machine-reported running presence implies background work.
"""

import asyncio
import dataclasses as dc
import logging
import time
import typing as typ

import msgspec

from ishiban.background_diagnostics import warn_probe_failure
from ishiban.background_policy import (
    LIVE_STATUS_RECENCY_WINDOW_MS,
    MAX_LIVE_STATUS_PROBES,
    NativeStatusFacts,
    classify_native_background,
    ordered_live_status_candidates,
    rotating_live_candidates,
    select_live_status_candidates,
)
from ishiban.background_state import BackgroundTaskTracker, background_sources_for
from ishiban.lody import JsonReadOptions, read_json_value
from ishiban.protocol import ProtocolError
from ishiban.read_failure import read_failure_category
from ishiban.task_ownership import cancel_and_reap

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.domain import CatalogueEntry
    from ishiban.protocol import RawSession

LOGGER = logging.getLogger(__name__)
__all__ = [
    "LIVE_STATUS_RECENCY_WINDOW_MS",
    "MAX_LIVE_STATUS_PROBES",
    "LiveBackgroundSweeper",
    "decode_native_background_status",
    "read_native_background_status",
    "select_live_status_candidates",
]

LIVE_STATUS_CONCURRENCY = 4
LIVE_STATUS_DEADLINE_SECONDS = 20.0
LIVE_STATUS_MAX_BYTES = 1_048_576


class _PersistedStatus(msgspec.Struct, rename="camel"):
    """Persisted status object returned by ``lody session status --json``."""

    type: str | None = None


class _LiveStatus(msgspec.Struct, rename="camel"):
    """Machine live-status block returned by ``lody session status --json``."""

    state: str | None = None
    source: str | None = None


class _SessionStatusResponse(msgspec.Struct, rename="camel"):
    """Minimal validated fields from ``lody session status --json``."""

    ok: bool = False
    session_id: str = ""
    status: _PersistedStatus | None = None
    live_status: _LiveStatus | None = None
    active_turn: object | None = None


def decode_native_background_status(
    raw: bytes, *, expected_session_id: str
) -> bool | None:
    """Classify one ``lody session status --json`` payload.

    Returns
    -------
    bool or None
        ``True`` when the session is persisted idle with machine-reported
        running presence and no active turn, ``False`` when confirmed inactive
        or running a normal turn, or ``None`` when the response is unusable.
    """
    try:
        return _classify_native_payload(raw, expected_session_id)
    except msgspec.DecodeError:
        return None


def _classify_native_payload(raw: bytes, expected_session_id: str) -> bool | None:
    """Decode identity-bound Lody JSON before applying pure status policy.

    Returns
    -------
    bool or None
        Confirmed or unavailable native background membership.

    """
    payload = msgspec.json.decode(raw, type=_SessionStatusResponse)
    if (payload.ok, payload.session_id) != (True, expected_session_id):
        return None
    return classify_native_background(
        NativeStatusFacts(
            persisted_state=payload.status.type if payload.status else None,
            live_state=payload.live_status.state if payload.live_status else None,
            live_source=payload.live_status.source if payload.live_status else None,
            has_active_turn=payload.active_turn is not None,
        )
    )


async def read_native_background_status(
    workspace: str,
    session_id: str,
    executable: str = "lody",
    *,
    record_failure: cabc.Callable[[str], None] | None = None,
) -> bool | None:
    """Query one session's live status via the public Lody CLI within bounds.

    A scheduled sweep supplies ``record_failure`` to collect fixed categories
    for one aggregate warning. Direct reads retain their own warning.

    Returns
    -------
    bool or None
        Confirmed native background-work flag, or ``None`` on probe failure.
    """
    command = (
        executable,
        "session",
        "status",
        session_id,
        "--workspace",
        workspace,
        "--json",
    )
    options = JsonReadOptions(
        max_bytes=LIVE_STATUS_MAX_BYTES,
        deadline_seconds=LIVE_STATUS_DEADLINE_SECONDS,
        allow_transport_logs=True,
        allow_array=False,
    )
    try:
        raw = await read_json_value(command, options)
        result = _classify_native_payload(raw, session_id)
    except (OSError, TimeoutError, ProtocolError, msgspec.DecodeError) as error:
        if record_failure is None:
            warn_probe_failure(LOGGER, "native", error)
        else:
            record_failure(read_failure_category(error))
        return None
    if result is None:
        if record_failure is None:
            LOGGER.warning(
                "Background probe unavailable source=native category=unavailable"
            )
        else:
            record_failure("unavailable")
    return result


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
        self.publication_lock = asyncio.Lock()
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
        return await _NativeSweepBatch(self, persist_entry, read_status).run(candidates)

    async def apply_status(
        self,
        session_id: str,
        persist_entry: cabc.Callable[[CatalogueEntry], cabc.Awaitable[object]],
        *,
        is_active: bool,
    ) -> bool:
        """Apply one batch-owned native result under the publication lock.

        The sweep batch is this command's only caller. It holds the catalogue
        revision fence and serializes the write with catalogue publication.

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


@dc.dataclass(slots=True)
class _NativeSweepBatch:
    """Own one sweep's bounded child tasks and aggregate failure count."""

    sweeper: LiveBackgroundSweeper
    persist_entry: cabc.Callable[[CatalogueEntry], cabc.Awaitable[object]]
    read_status: cabc.Callable[[str, str, str], cabc.Awaitable[bool | None]]
    revision: int = dc.field(init=False)
    semaphore: asyncio.Semaphore = dc.field(init=False)
    updated: int = 0
    failure_counts: dict[str, int] = dc.field(default_factory=dict)

    def __post_init__(self) -> None:
        """Capture the catalogue fence before any status subprocess starts."""
        self.revision = self.sweeper._catalogue_revision
        self.semaphore = asyncio.Semaphore(LIVE_STATUS_CONCURRENCY)

    async def run(self, candidates: list[str]) -> int:
        """Probe and reap every selected child before reporting one outcome.

        Returns
        -------
        int
            Persisted native membership changes in this bounded sweep.
        """
        tasks = [asyncio.create_task(self._probe_one(sid)) for sid in candidates]
        try:
            await asyncio.gather(*tasks)
        finally:
            await cancel_and_reap(tasks)
        for category in ("deadline", "protocol", "cli", "unavailable"):
            count = self.failure_counts.get(category, 0)
            if count:
                LOGGER.warning(
                    "Native background sweep probes unavailable category=%s count=%d",
                    category,
                    count,
                )
        return self.updated

    def record_failure(self, category: str) -> None:
        """Count one fixed failure label without retaining session identity."""
        self.failure_counts[category] = self.failure_counts.get(category, 0) + 1

    async def _probe_one(self, session_id: str) -> None:
        """Probe under the shared semaphore and persist only current results."""
        async with self.semaphore:
            if self.read_status is read_native_background_status:
                status = await read_native_background_status(
                    self.sweeper.workspace,
                    session_id,
                    self.sweeper.executable,
                    record_failure=self.record_failure,
                )
            else:
                status = await self.read_status(
                    self.sweeper.workspace, session_id, self.sweeper.executable
                )
        if status is None:
            if self.read_status is not read_native_background_status:
                self.record_failure("unavailable")
            return
        async with self.sweeper.publication_lock:
            if self.revision != self.sweeper._catalogue_revision:
                return
            if await self.sweeper.apply_status(
                session_id, self.persist_entry, is_active=status
            ):
                self.updated += 1
