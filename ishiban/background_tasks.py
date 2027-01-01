"""Read-only Lody automation-wait and session-schedule probes.

For example, ``read_background_tasks("leynos")`` queries enabled schedules
targeting existing sessions and active local-daemon automation waits within
explicit output and time bounds, degrading gracefully when the local daemon
is stopped or either probe is unavailable.

The probes never mutate the checkpoint, tracker or snapshot they are given.
The schedule probe returns its proposed ``ScheduleScan`` checkpoint in the
lookup, and the collector commits it at the tracker update.
"""

import asyncio
import typing as typ

import msgspec

from ishiban import diagnostics
from ishiban.background_diagnostics import warn_probe_failure
from ishiban.background_schedule import (
    ScheduleScanRequest,
)
from ishiban.background_schedule import (
    advance_schedule_scan as _advance_schedule_scan,
)
from ishiban.background_schedule_policy import ScheduleScan
from ishiban.background_state import BackgroundTaskLookup, BackgroundTaskTracker
from ishiban.lody import JsonReadOptions, read_json_value
from ishiban.lody_turns import Turns
from ishiban.protocol import ProtocolError

if typ.TYPE_CHECKING:
    import collections.abc as cabc

MAX_BACKGROUND_BYTES = 4 * 1024 * 1024
BACKGROUND_DEADLINE_SECONDS = 20.0
ACTIVE_AUTOMATION_STATES = frozenset({"waiting", "checking"})
LOGGER = diagnostics.get_logger("ishiban.background_tasks")
__all__ = ["BackgroundTaskLookup", "BackgroundTaskTracker", "read_background_tasks"]


class _AutomationWait(msgspec.Struct, rename="camel"):
    """Minimal validated fields needed from ``lody automation list --json``."""

    session_id: str = ""
    state: str = ""


class _AutomationListEnvelope(msgspec.Struct, rename="camel"):
    """Optional object wrapper or error envelope from ``lody automation list``."""

    ok: bool | None = None
    waits: list[_AutomationWait] | None = None
    result: list[_AutomationWait] | None = None


async def read_background_tasks(
    workspace: str,
    executable: str = "lody",
    *,
    schedule_scan: ScheduleScan | None = None,
    known_session_ids: frozenset[str] | None = None,
) -> BackgroundTaskLookup:
    """Read active automation waits and enabled session schedules.

    Under a shared budget each list waits a little for its own slot, so they run
    one after the other. Otherwise they run concurrently.

    Both probes are strictly read-only and bounded. When the local CLI daemon
    is not running, the automation probe returns unavailable without discarding
    cloud schedule results. The schedule adapter treats ``schedule_scan`` as
    read-only and proposes a replacement checkpoint in the lookup, which the
    caller commits when it updates its tracker.

    Returns
    -------
    BackgroundTaskLookup
        Session IDs, availability flags and the proposed schedule checkpoint.
    """
    turns = Turns()
    request = ScheduleScanRequest(
        scan=schedule_scan if schedule_scan is not None else ScheduleScan(),
        known_session_ids=known_session_ids,
    )
    automation_result, schedule_result = await asyncio.gather(
        turns.read(
            "automation.list",
            lambda: _read_automation_sessions(workspace, executable),
        ),
        turns.read(
            "schedule.list",
            lambda: _advance_schedule_scan(workspace, executable, request=request),
        ),
    )
    automation_sessions, automation_available = automation_result
    return BackgroundTaskLookup(
        automation_sessions=automation_sessions,
        schedule_sessions=schedule_result.sessions,
        automation_available=automation_available,
        schedule_available=schedule_result.available,
        schedule_scan=schedule_result.scan,
    )


def _list_command(executable: str, resource: str, workspace: str) -> tuple[str, ...]:
    """Build one bounded read-only ``lody <resource> list`` command vector.

    Returns
    -------
    tuple[str, ...]
        Fixed shell-free argument vector for ``schedule`` or ``automation``.
    """
    return (executable, resource, "list", "--workspace", workspace, "--json")


async def _read_probe(
    command: tuple[str, ...],
    *,
    is_object_only: bool,
    decode: cabc.Callable[[bytes], frozenset[str] | None],
) -> tuple[frozenset[str], bool]:
    """Run one bounded Lody probe and map expected CLI failures to unavailable.

    Returns
    -------
    tuple[frozenset[str], bool]
        Decoded session IDs and whether the probe produced a valid response.
    """
    try:
        raw = await read_json_value(
            command,
            JsonReadOptions(
                max_bytes=MAX_BACKGROUND_BYTES,
                deadline_seconds=BACKGROUND_DEADLINE_SECONDS,
                allow_transport_logs=True,
                allow_array=not is_object_only,
            ),
        )
        sessions = decode(raw)
    except (OSError, TimeoutError, ProtocolError, msgspec.DecodeError) as error:
        warn_probe_failure(LOGGER, "automation", error)
        return frozenset(), False
    if sessions is None:
        LOGGER.warning(
            "Background probe unavailable source=automation category=unavailable"
        )
        return frozenset(), False
    return sessions, True


async def _read_automation_sessions(
    workspace: str, executable: str
) -> tuple[frozenset[str], bool]:
    """Read active local-daemon automation waits with graceful degradation.

    Returns
    -------
    tuple[frozenset[str], bool]
        Session IDs with waiting/checking automations and probe availability.
    """
    return await _read_probe(
        _list_command(executable, "automation", workspace),
        is_object_only=False,
        decode=_decode_automation_sessions,
    )


def _decode_automation_sessions(raw: bytes) -> frozenset[str] | None:
    """Decode active waiting/checking automation sessions or unavailable daemon.

    Returns
    -------
    frozenset[str] or None
        Active session IDs, or ``None`` when the CLI reported an unavailable daemon.
    """
    waits = _decode_automation_waits(raw)
    if waits is None:
        return None
    return frozenset(
        wait.session_id
        for wait in waits
        if wait.session_id and wait.state in ACTIVE_AUTOMATION_STATES
    )


def _decode_automation_waits(raw: bytes) -> list[_AutomationWait] | None:
    """Decode either a bare JSON wait list or an automation response envelope.

    Returns
    -------
    list[_AutomationWait] or None
        Decoded waits, or ``None`` when the CLI reported an unavailable daemon.
    """
    if raw.startswith(b"["):
        return msgspec.json.decode(raw, type=list[_AutomationWait])
    envelope = msgspec.json.decode(raw, type=_AutomationListEnvelope)
    if envelope.ok is False:
        return None
    if envelope.waits is not None:
        return envelope.waits
    if envelope.result is not None:
        return envelope.result
    return None
