"""Read complete bounded Lody schedule pages for background-work provenance.

For example, ``advance_schedule_scan("workspace", "lody")`` follows numeric
``nextOffset`` values and rejects a partial or malformed page sequence.
"""

import asyncio
import dataclasses as dc
import logging
import typing as typ

import msgspec

from ishiban.background_diagnostics import warn_probe_failure
from ishiban.lody import JsonReadOptions, read_json_value
from ishiban.protocol import ProtocolError

MAX_SCHEDULE_PAGES = 32
MAX_SCHEDULE_BYTES = 4 * 1024 * 1024
MAX_SCHEDULE_MATCHES = 8_192
MAX_SCHEDULE_MATCH_BYTES = 4 * 1024 * 1024
MAX_SCHEDULE_OFFSET = 9_223_372_036_854_775_807
SCHEDULE_DEADLINE_SECONDS = 20.0
LOGGER = logging.getLogger(__name__)

type ScheduleFailure = typ.Literal["deadline", "protocol", "cli", "capacity"]


@dc.dataclass(frozen=True, slots=True)
class ScheduleAdvance:
    """One bounded scan step and its explicit failure category, if any."""

    sessions: frozenset[str] = frozenset()
    available: bool = False
    failure_kind: ScheduleFailure | None = None


@dc.dataclass(slots=True)
class ScheduleScan:
    """Hold one collector's incomplete schedule scan across bounded refreshes.

    For example, after 32 pages the next collector refresh starts at the
    stored offset while the last complete schedule result remains published.
    A changed catalogue ID set restarts the scan so a complete result cannot
    omit newly eligible sessions or retain removed ones.
    """

    next_offset: int = 0
    matched_sessions: set[str] = dc.field(default_factory=set)
    known_session_ids: frozenset[str] | None = None
    previous_complete: frozenset[str] | None = None

    def discard(self) -> None:
        """Discard uncertain page progress and any unverified complete scan."""
        self.next_offset = 0
        self.matched_sessions = set()
        self.previous_complete = None

    def checkpoint(self, offset: int, sessions: set[str]) -> None:
        """Retain only validated page progress for the next bounded refresh."""
        self.next_offset = offset
        self.matched_sessions = sessions

    def accepts_complete(
        self, sessions: frozenset[str], *, is_single_page: bool
    ) -> bool:
        """Publish one-page scans immediately or two agreeing full scans.

        Returns
        -------
        bool
            Whether this complete result is safe to publish.
        """
        if self.previous_complete is None and is_single_page:
            return True
        if self.previous_complete == sessions:
            self.previous_complete = None
            return True
        if self.previous_complete is not None:
            LOGGER.warning("Background schedule scan reset category=scan_changed")
        self.previous_complete = sessions
        return False

    def consume(self, known_session_ids: frozenset[str] | None) -> tuple[int, set[str]]:
        """Take validated progress, resetting it on a changed catalogue.

        For example, a resumed scan at offset 30 returns that offset and its
        matches while leaving an empty checkpoint if the caller is cancelled.

        Returns
        -------
        tuple[int, set[str]]
            Next offset and matches validated before this refresh.
        """
        if self.known_session_ids != known_session_ids:
            if self.known_session_ids is not None and self.next_offset:
                LOGGER.warning(
                    "Background schedule checkpoint discarded "
                    "category=catalogue_changed"
                )
            self.discard()
            self.known_session_ids = known_session_ids
        offset, sessions = self.next_offset, self.matched_sessions
        self.next_offset = 0
        self.matched_sessions = set()
        return offset, sessions


class _ScheduleDestination(msgspec.Struct, rename="camel"):
    """Destination descriptor for one Lody scheduled task."""

    kind: str = ""
    session_id: str | None = None


class _ScheduleRecord(msgspec.Struct, rename="camel"):
    """Minimal validated fields needed from ``lody schedule list --json``."""

    enabled: bool = False
    destination: _ScheduleDestination | None = None


class _ScheduleListResponse(msgspec.Struct, rename="camel"):
    """Typed envelope returned by ``lody schedule list --json``."""

    schedules: list[_ScheduleRecord]
    next_offset: int | None = None


def _session_ids(page: _ScheduleListResponse) -> set[str]:
    """Select enabled existing-session destinations from one valid page.

    Returns
    -------
    set[str]
        Distinct targeted session IDs on this page.
    """
    return {
        destination.session_id
        for record in page.schedules
        if record.enabled
        and (destination := record.destination) is not None
        and destination.kind == "existing_session"
        and destination.session_id
    }


def _within_scan_bounds(sessions: set[str]) -> bool:
    """Keep retained matching identities within the collector's memory cap.

    Returns
    -------
    bool
        Whether count and encoded ID bytes both fit the scan budget.
    """
    return (
        len(sessions) <= MAX_SCHEDULE_MATCHES
        and sum(len(session_id.encode()) for session_id in sessions)
        <= MAX_SCHEDULE_MATCH_BYTES
    )


def _retain_page_matches(
    sessions: set[str],
    page: _ScheduleListResponse,
    known_session_ids: frozenset[str] | None,
) -> bool:
    """Add relevant matches and enforce standalone scan memory bounds.

    Returns
    -------
    bool
        Whether the accumulated matches fit the applicable bound.
    """
    page_sessions = _session_ids(page)
    if known_session_ids is not None:
        page_sessions.intersection_update(known_session_ids)
    sessions.update(page_sessions)
    return known_session_ids is not None or _within_scan_bounds(sessions)


def _checked_next_offset(page: _ScheduleListResponse, current: int) -> int | None:
    """Accept one forward continuation inside the signed offset range.

    Returns
    -------
    int or None
        Next offset, or ``None`` on the complete final page.

    Raises
    ------
    ProtocolError
        If the continuation repeats, reverses, or exceeds the supported range.
    """
    next_offset = page.next_offset
    if next_offset is None:
        return None
    if not current < next_offset <= MAX_SCHEDULE_OFFSET:
        message = "Schedule continuation is invalid."
        raise ProtocolError(message)
    return next_offset


@dc.dataclass(slots=True)
class _ScanProgress:
    """Validated offset and matches held by one bounded refresh attempt."""

    offset: int
    sessions: set[str]


async def _run_schedule_pages(
    command_base: tuple[str, ...],
    scan: ScheduleScan,
    progress: _ScanProgress,
    known_session_ids: frozenset[str] | None,
) -> ScheduleAdvance:
    """Read bounded pages while updating only validated in-memory progress.

    Returns
    -------
    ScheduleAdvance
        A complete verified result, a capacity failure or unfinished progress.
    """
    options = JsonReadOptions(
        max_bytes=MAX_SCHEDULE_BYTES,
        deadline_seconds=SCHEDULE_DEADLINE_SECONDS,
        allow_transport_logs=True,
        allow_array=False,
    )
    async with asyncio.timeout(SCHEDULE_DEADLINE_SECONDS):
        for _ in range(MAX_SCHEDULE_PAGES):
            command = (*command_base, "--offset", str(progress.offset))
            raw = await read_json_value(command, options)
            page = msgspec.json.decode(raw, type=_ScheduleListResponse)
            next_offset = _checked_next_offset(page, progress.offset)
            if not _retain_page_matches(progress.sessions, page, known_session_ids):
                LOGGER.warning("Background schedule scan discarded category=capacity")
                scan.discard()
                return ScheduleAdvance(failure_kind="capacity")
            if next_offset is not None:
                progress.offset = next_offset
                continue
            complete = frozenset(progress.sessions)
            if scan.accepts_complete(complete, is_single_page=progress.offset == 0):
                return ScheduleAdvance(complete, available=True)
            progress.offset, progress.sessions = 0, set()
    return ScheduleAdvance()


async def advance_schedule_scan(
    workspace: str,
    executable: str,
    *,
    scan: ScheduleScan | None = None,
    known_session_ids: frozenset[str] | None = None,
) -> ScheduleAdvance:
    """Follow Lody schedule pages within one total deadline and page cap.

    For example, a failed later page returns unavailable so the tracker retains
    the last complete result rather than replacing it with partial evidence.
    Collector reads retain only IDs in their current catalogue; standalone
    reads keep the fixed count and byte limits.

    Returns
    -------
    ScheduleAdvance
        Complete matches, availability and a fixed failure category.

    Raises
    ------
    asyncio.CancelledError
        If the caller cancels; incomplete progress is discarded.
    """
    active_scan = scan if scan is not None else ScheduleScan()
    progress = _ScanProgress(*active_scan.consume(known_session_ids))
    command_base = (executable, "schedule", "list", "--workspace", workspace, "--json")
    try:
        result = await _run_schedule_pages(
            command_base, active_scan, progress, known_session_ids
        )
    except TimeoutError as error:
        warn_probe_failure(LOGGER, "schedule", error)
        active_scan.checkpoint(progress.offset, progress.sessions)
        return ScheduleAdvance(failure_kind="deadline")
    except (OSError, ProtocolError, msgspec.DecodeError) as error:
        warn_probe_failure(LOGGER, "schedule", error)
        active_scan.discard()
        return ScheduleAdvance(
            failure_kind="cli" if isinstance(error, OSError) else "protocol"
        )
    except asyncio.CancelledError:
        active_scan.discard()
        raise
    if result.failure_kind is None and not result.available:
        active_scan.checkpoint(progress.offset, progress.sessions)
    return result
