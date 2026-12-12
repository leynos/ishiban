"""Read complete bounded Lody schedule pages for background-work provenance.

For example, ``read_schedule_sessions("workspace", "lody")`` follows numeric
``nextOffset`` values and rejects a partial or malformed page sequence.
"""

import asyncio

import msgspec

from ishiban.lody import JsonReadOptions, read_json_value
from ishiban.protocol import ProtocolError

MAX_SCHEDULE_PAGES = 32
MAX_SCHEDULE_BYTES = 4 * 1024 * 1024
SCHEDULE_DEADLINE_SECONDS = 20.0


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


async def read_schedule_sessions(
    workspace: str, executable: str
) -> tuple[frozenset[str], bool]:
    """Follow Lody schedule pages within one total deadline and page cap.

    For example, a failed later page returns unavailable so the tracker retains
    the last complete result rather than replacing it with partial evidence.

    Returns
    -------
    tuple[frozenset[str], bool]
        Complete matching session IDs and whether every page was valid.
    """
    sessions: set[str] = set()
    offset = 0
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
                sessions.update(_session_ids(page))
                next_offset = page.next_offset
                if next_offset is None:
                    return frozenset(sessions), True
                if next_offset <= offset:
                    return frozenset(), False
                offset = next_offset
    except OSError, TimeoutError, ProtocolError, msgspec.DecodeError:
        return frozenset(), False
    return frozenset(), False
