"""Adapt bounded Lody schedule pages to pure scan policy.

``ishiban.background_tasks`` calls this adapter and retains ``ScheduleScan``
checkpoints. JSON decoding, the total deadline and ``read_json_value`` stay
here. ``ishiban.background_schedule_policy`` verifies page continuation,
membership bounds and ``ScheduleAdvance`` decisions.

A read never mutates its caller's ``ScheduleScan``. The proposed replacement
checkpoint travels in ``ScheduleAdvance.scan``, and the collector commits it
when it updates the tracker, which is the owning command.

For example, a deadline returns ``ScheduleAdvance(failure_kind="deadline")``
whose proposed checkpoint resumes after every page that was already validated.
"""

import asyncio
import collections.abc as cabc
import dataclasses as dc

import msgspec

from ishiban import diagnostics, protocol
from ishiban.background_diagnostics import warn_probe_failure
from ishiban.background_schedule_policy import (
    InvalidScheduleOffsetError,
    ScheduleAdvance,
    ScheduleReason,
    ScheduleScan,
    checked_next_offset,
    retain_page_matches,
)
from ishiban.lody import JsonReadOptions, read_json_value
from ishiban.lody_admission import ACTIVE, DeferredError

MAX_SCHEDULE_PAGES = 32
MAX_SCHEDULE_BYTES = 4 * 1024 * 1024
SCHEDULE_DEADLINE_SECONDS = 20.0
LOGGER = diagnostics.get_logger("ishiban.background_schedule")

# A caller may inject its own deadline context for deterministic tests.
type DeadlineFactory = cabc.Callable[[float], asyncio.Timeout]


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


@dc.dataclass(frozen=True, slots=True)
class ScheduleScanRequest:
    """Caller-supplied retained scan, catalogue scope and deadline seam."""

    scan: ScheduleScan = dc.field(default_factory=ScheduleScan)
    known_session_ids: frozenset[str] | None = None
    deadline: DeadlineFactory = asyncio.timeout


def schedule_command(executable: str, workspace: str) -> tuple[str, ...]:
    """Build the read-only ``lody schedule list`` command vector.

    Returns
    -------
    tuple[str, ...]
        Shell-free argument vector, including the JSON output flag.
    """
    return (executable, "schedule", "list", "--workspace", workspace, "--json")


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


def _log_scan_reason(reason: ScheduleReason | None) -> None:
    """Report a fixed policy reset category at the transport boundary.

    For example, a changed catalogue emits ``category=catalogue_changed``.
    """
    if reason is None:
        return
    label = "checkpoint discarded" if reason == "catalogue_changed" else "scan reset"
    LOGGER.warning(f"Background schedule {label} category={reason}")


@dc.dataclass(slots=True)
class _ScanProgress:
    """Validated offset, matches and scan held by one bounded refresh attempt."""

    scan: ScheduleScan
    offset: int
    sessions: set[str]
    deadline: DeadlineFactory


def _schedule_read_options(offset: int) -> JsonReadOptions:
    """Return the fixed bounds and framing for one schedule page read.

    Returns
    -------
    JsonReadOptions
        Byte, deadline, transport-log and root-object bounds.
    """
    return JsonReadOptions(
        max_bytes=MAX_SCHEDULE_BYTES,
        deadline_seconds=SCHEDULE_DEADLINE_SECONDS,
        allow_transport_logs=True,
        allow_array=False,
        validate_success=lambda raw: _checked_next_offset(
            msgspec.json.decode(raw, type=_ScheduleListResponse), offset
        ),
    )


async def _read_one_page(
    command_base: tuple[str, ...],
    progress: _ScanProgress,
    known_session_ids: frozenset[str] | None,
) -> ScheduleAdvance | None:
    """Read one page and report either a result or continued progress.

    Returns
    -------
    ScheduleAdvance or None
        A capacity failure or a verified complete scan with its proposal, or
        ``None`` when the scan must continue from the next offset.
    """
    command = (*command_base, "--offset", str(progress.offset))
    raw = await read_json_value(command, _schedule_read_options(progress.offset))
    page = msgspec.json.decode(raw, type=_ScheduleListResponse)
    next_offset = _checked_next_offset(page, progress.offset)
    if not _retain_page_matches(progress.sessions, page, known_session_ids):
        LOGGER.warning("Background schedule scan discarded category=capacity")
        return ScheduleAdvance(failure_kind="capacity", scan=progress.scan.discarded())
    if next_offset is not None:
        progress.offset = next_offset
        return None
    verdict = progress.scan.completed(
        frozenset(progress.sessions), is_single_page=progress.offset == 0
    )
    progress.scan = verdict.scan
    _log_scan_reason(verdict.reason)
    if verdict.is_accepted:
        return ScheduleAdvance(
            frozenset(progress.sessions), available=True, scan=verdict.scan
        )
    progress.offset, progress.sessions = 0, set()
    return None


async def _run_schedule_pages(
    command_base: tuple[str, ...],
    progress: _ScanProgress,
    known_session_ids: frozenset[str] | None,
) -> ScheduleAdvance:
    """Read bounded pages and return a result carrying the proposed checkpoint.

    Returns
    -------
    ScheduleAdvance
        A complete verified result, a capacity failure or unfinished progress,
        each with its proposed replacement checkpoint.
    """
    async with progress.deadline(SCHEDULE_DEADLINE_SECONDS):
        for _ in range(1 if ACTIVE.get() else MAX_SCHEDULE_PAGES):
            result = await _read_one_page(command_base, progress, known_session_ids)
            if result is not None:
                return result
    return ScheduleAdvance(
        scan=progress.scan.checkpointed(progress.offset, progress.sessions)
    )


async def advance_schedule_scan(
    workspace: str,
    executable: str,
    *,
    request: ScheduleScanRequest | None = None,
) -> ScheduleAdvance:
    """Follow Lody schedule pages within one total deadline and page cap.

    For example, a failed later page returns unavailable so the tracker retains
    the last complete result rather than replacing it with partial evidence.
    Collector reads retain only IDs in their current catalogue; standalone
    reads keep the fixed count and byte limits.

    ``request.scan`` is a read-only input. The proposed replacement checkpoint
    is ``ScheduleAdvance.scan``; the owning collector commits it at its tracker
    update.

    Returns
    -------
    ScheduleAdvance
        Complete matches, availability, a fixed failure category and the
        proposed replacement checkpoint.

    Raises
    ------
    asyncio.CancelledError
        If the caller cancels; no replacement checkpoint is proposed.
    """
    active = ScheduleScanRequest() if request is None else request
    resumed = active.scan.resume(active.known_session_ids)
    _log_scan_reason(resumed.reason)
    progress = _ScanProgress(
        resumed.scan, resumed.offset, resumed.sessions, active.deadline
    )
    command_base = schedule_command(executable, workspace)
    try:
        return await _run_schedule_pages(
            command_base, progress, active.known_session_ids
        )
    except DeferredError:
        return ScheduleAdvance(
            scan=resumed.scan.checkpointed(resumed.offset, resumed.sessions)
        )
    except TimeoutError as error:
        warn_probe_failure(LOGGER, "schedule", error)
        return ScheduleAdvance(
            failure_kind="deadline",
            scan=progress.scan.checkpointed(progress.offset, progress.sessions),
        )
    except (OSError, protocol.ProtocolError, msgspec.DecodeError) as error:
        warn_probe_failure(LOGGER, "schedule", error)
        return ScheduleAdvance(
            failure_kind="cli" if isinstance(error, OSError) else "protocol",
            scan=progress.scan.discarded(),
        )
    except asyncio.CancelledError:
        raise
