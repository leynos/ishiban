"""Read complete bounded Lody schedule pages for background-work provenance.

For example, ``read_schedule_sessions("workspace", "lody")`` follows numeric
``nextOffset`` values and rejects a partial or malformed page sequence.
"""

import asyncio
import dataclasses as dc

import msgspec

from ishiban.lody import JsonReadOptions, read_json_value
from ishiban.protocol import ProtocolError

MAX_SCHEDULE_PAGES = 32
MAX_SCHEDULE_BYTES = 4 * 1024 * 1024
MAX_SCHEDULE_MATCHES = 8_192
MAX_SCHEDULE_MATCH_BYTES = 4 * 1024 * 1024
MAX_SCHEDULE_OFFSET = 9_223_372_036_854_775_807
SCHEDULE_DEADLINE_SECONDS = 20.0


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
            self.next_offset = 0
            self.matched_sessions = set()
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


async def read_schedule_sessions(
    workspace: str,
    executable: str,
    *,
    scan: ScheduleScan | None = None,
    known_session_ids: frozenset[str] | None = None,
) -> tuple[frozenset[str], bool]:
    """Follow Lody schedule pages within one total deadline and page cap.

    For example, a failed later page returns unavailable so the tracker retains
    the last complete result rather than replacing it with partial evidence.
    Collector reads retain only IDs in their current catalogue; standalone
    reads keep the fixed count and byte limits.

    Returns
    -------
    tuple[frozenset[str], bool]
        Complete matching session IDs and whether every page was valid.
    """
    active_scan = scan if scan is not None else ScheduleScan()
    offset, sessions = active_scan.consume(known_session_ids)
    options = JsonReadOptions(
        max_bytes=MAX_SCHEDULE_BYTES,
        deadline_seconds=SCHEDULE_DEADLINE_SECONDS,
        allow_transport_logs=True,
        allow_array=False,
    )
    try:
        async with asyncio.timeout(SCHEDULE_DEADLINE_SECONDS):
            for _ in range(MAX_SCHEDULE_PAGES):
                command = (
                    executable,
                    "schedule",
                    "list",
                    "--workspace",
                    workspace,
                    "--json",
                    "--offset",
                    str(offset),
                )
                raw = await read_json_value(command, options)
                page = msgspec.json.decode(raw, type=_ScheduleListResponse)
                page_sessions = _session_ids(page)
                if known_session_ids is not None:
                    page_sessions.intersection_update(known_session_ids)
                sessions.update(page_sessions)
                if known_session_ids is None and not _within_scan_bounds(sessions):
                    return frozenset(), False
                next_offset = _checked_next_offset(page, offset)
                if next_offset is None:
                    return frozenset(sessions), True
                offset = next_offset
    except TimeoutError:
        active_scan.next_offset = offset
        active_scan.matched_sessions = sessions
        return frozenset(), False
    except OSError, ProtocolError, msgspec.DecodeError:
        return frozenset(), False
    active_scan.next_offset = offset
    active_scan.matched_sessions = sessions
    return frozenset(), False
