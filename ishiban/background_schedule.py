"""Adapt bounded Lody schedule pages to pure scan policy.

``ishiban.background_tasks`` calls this adapter and retains ``ScheduleScan``
checkpoints. JSON decoding, the total deadline and ``read_json_value`` stay
here. ``ishiban.background_schedule_policy`` verifies page continuation,
membership bounds and ``ScheduleAdvance`` decisions.
"""

import asyncio
import dataclasses as dc
import logging
import typing as typ

import msgspec

from ishiban import protocol
from ishiban.background_diagnostics import warn_probe_failure
from ishiban.background_schedule_policy import (
    InvalidScheduleOffsetError,
    ScheduleAdvance,
    ScheduleScan,
    checked_next_offset,
    retain_page_matches,
)
from ishiban.lody import JsonReadOptions, read_json_value

if typ.TYPE_CHECKING:
    import collections.abc as cabc

MAX_SCHEDULE_PAGES = 32
MAX_SCHEDULE_BYTES = 4 * 1024 * 1024
SCHEDULE_DEADLINE_SECONDS = 20.0
LOGGER = logging.getLogger(__name__)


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


def _retain_page_matches(
    sessions: set[str],
    page: _ScheduleListResponse,
    known_session_ids: frozenset[str] | None,
) -> bool:
    """Translate decoded destinations into pure bounded match policy.

    Returns
    -------
    bool
        Whether the retained matches stay within the scan budget.
    """
    return retain_page_matches(sessions, _session_ids(page), known_session_ids)


def _checked_next_offset(page: _ScheduleListResponse, current: int) -> int | None:
    """Translate invalid pure continuation evidence into a protocol fault.

    Returns
    -------
    int or None
        Forward continuation or the final-page marker.

    Raises
    ------
    ProtocolError
        If the page continuation repeats, reverses or exceeds the bound.
    """
    try:
        return checked_next_offset(page.next_offset, current)
    except InvalidScheduleOffsetError:
        message = "Schedule continuation is invalid."
        raise protocol.ProtocolError(message) from None


def _log_scan_reason(scan: ScheduleScan) -> None:
    """Report a fixed policy reset category at the transport boundary."""
    if reason := scan.take_reason():
        label = (
            "checkpoint discarded" if reason == "catalogue_changed" else "scan reset"
        )
        LOGGER.warning("Background schedule %s category=%s", label, reason)


@dc.dataclass(slots=True)
class _ScanProgress:
    """Validated offset and matches held by one bounded refresh attempt."""

    offset: int
    sessions: set[str]
    deadline: cabc.Callable[[float], asyncio.Timeout]


class ScheduleScanOptions(typ.TypedDict, total=False):
    """Caller-supplied scan state, catalogue scope and deadline seam."""

    scan: ScheduleScan | None
    known_session_ids: frozenset[str] | None
    deadline: cabc.Callable[[float], asyncio.Timeout]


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
    async with progress.deadline(SCHEDULE_DEADLINE_SECONDS):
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
            accepted = scan.accepts_complete(
                complete, is_single_page=progress.offset == 0
            )
            _log_scan_reason(scan)
            if accepted:
                return ScheduleAdvance(complete, available=True)
            progress.offset, progress.sessions = 0, set()
    return ScheduleAdvance()


async def advance_schedule_scan(
    workspace: str,
    executable: str,
    **options: typ.Unpack[ScheduleScanOptions],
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
    active_scan = options.get("scan") or ScheduleScan()
    known_session_ids = options.get("known_session_ids")
    progress = _ScanProgress(
        *active_scan.consume(known_session_ids),
        deadline=options.get("deadline", asyncio.timeout),
    )
    _log_scan_reason(active_scan)
    command_base = (executable, "schedule", "list", "--workspace", workspace, "--json")
    try:
        result = await _run_schedule_pages(
            command_base, active_scan, progress, known_session_ids
        )
    except TimeoutError as error:
        warn_probe_failure(LOGGER, "schedule", error)
        active_scan.checkpoint(progress.offset, progress.sessions)
        return ScheduleAdvance(failure_kind="deadline")
    except (OSError, protocol.ProtocolError, msgspec.DecodeError) as error:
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
