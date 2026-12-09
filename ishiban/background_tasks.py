"""Read-only Lody automation-wait and session-schedule probes.

For example, ``read_background_tasks("leynos")`` queries enabled schedules
targeting existing sessions and active local-daemon automation waits within
explicit output and time bounds, degrading gracefully when the local daemon
is stopped or either probe is unavailable.
"""

import asyncio
import dataclasses as dc
import typing as typ

import msgspec

from ishiban.lody import JsonReadOptions, read_json_value
from ishiban.protocol import ProtocolError

if typ.TYPE_CHECKING:
    import collections.abc as cabc

MAX_BACKGROUND_BYTES = 4 * 1024 * 1024
BACKGROUND_DEADLINE_SECONDS = 20.0
ACTIVE_AUTOMATION_STATES = frozenset({"waiting", "checking"})


@dc.dataclass(frozen=True, slots=True)
class BackgroundTaskLookup:
    """Carry active background-task session IDs and per-source availability."""

    automation_sessions: frozenset[str] = frozenset()
    schedule_sessions: frozenset[str] = frozenset()
    automation_available: bool = False
    schedule_available: bool = False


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

    schedules: list[_ScheduleRecord] = msgspec.field(default_factory=list)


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
    workspace: str, executable: str = "lody"
) -> BackgroundTaskLookup:
    """Read active automation waits and enabled session schedules concurrently.

    Both probes are strictly read-only and bounded. When the local CLI daemon
    is not running, the automation probe returns unavailable without discarding
    cloud schedule results.

    Returns
    -------
    BackgroundTaskLookup
        Session IDs per source alongside explicit availability flags.
    """
    automation_result, schedule_result = await asyncio.gather(
        _read_automation_sessions(workspace, executable),
        _read_schedule_sessions(workspace, executable),
    )
    automation_sessions, automation_available = automation_result
    schedule_sessions, schedule_available = schedule_result
    return BackgroundTaskLookup(
        automation_sessions=automation_sessions,
        schedule_sessions=schedule_sessions,
        automation_available=automation_available,
        schedule_available=schedule_available,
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
    except OSError, TimeoutError, ProtocolError, msgspec.DecodeError:
        return frozenset(), False
    if sessions is None:
        return frozenset(), False
    return sessions, True


async def _read_schedule_sessions(
    workspace: str, executable: str
) -> tuple[frozenset[str], bool]:
    """Read enabled schedules targeting an existing session over Lody CLI.

    Returns
    -------
    tuple[frozenset[str], bool]
        Matching session IDs and whether the schedule probe succeeded.
    """
    return await _read_probe(
        _list_command(executable, "schedule", workspace),
        is_object_only=True,
        decode=_decode_schedule_sessions,
    )


def _decode_schedule_sessions(raw: bytes) -> frozenset[str]:
    """Decode ``lody schedule list`` JSON into targeted session IDs.

    Returns
    -------
    frozenset[str]
        Distinct nonempty session IDs with an enabled scheduled continuation.
    """
    payload = msgspec.json.decode(raw, type=_ScheduleListResponse)
    return frozenset(
        session_id
        for schedule in payload.schedules
        if (session_id := _schedule_target_session(schedule)) is not None
    )


def _schedule_target_session(schedule: _ScheduleRecord) -> str | None:
    """Return the target session ID for an enabled existing-session schedule.

    Returns
    -------
    str or None
        Nonempty session ID when the schedule targets an existing session.
    """
    destination = schedule.destination
    if not schedule.enabled or destination is None:
        return None
    if destination.kind != "existing_session" or not destination.session_id:
        return None
    return destination.session_id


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


def _hydrated_native_session_id(item: object) -> str | None:
    """Extract a session ID carrying persisted ``native_background`` provenance.

    Returns
    -------
    str or None
        Session ID when the snapshot row retains ``native_background`` work.
    """
    if not isinstance(item, dict):
        return None
    session_id = item.get("sessionId")
    sources = item.get("backgroundTaskSources")
    if not isinstance(session_id, str) or not isinstance(sources, list):
        return None
    return session_id if "native_background" in sources else None


def background_sources_for(
    session_id: str,
    *,
    automation_sessions: cabc.Set[str],
    schedule_sessions: cabc.Set[str],
    native_background_sessions: cabc.Set[str] = frozenset(),
) -> list[str]:
    """Return sorted active background-task source labels for one session.

    Returns
    -------
    list[str]
        Active source labels from ``"automation"``, ``"schedule"``, and
        ``"native_background"``.
    """
    sources: list[str] = []
    if session_id in automation_sessions:
        sources.append("automation")
    if session_id in schedule_sessions:
        sources.append("schedule")
    if session_id in native_background_sessions:
        sources.append("native_background")
    return sources


class BackgroundTaskTracker:
    """Retain the latest available background-work sets per source.

    For example, a transient schedule-read error preserves earlier schedule
    evidence while an available automation or live-status probe still updates.
    """

    def __init__(self) -> None:
        """Start with no known active background tasks."""
        self.automation_sessions: frozenset[str] = frozenset()
        self.schedule_sessions: frozenset[str] = frozenset()
        self._native_background_sessions: set[str] = set()
        self.is_hydrated = False

    def hydrate_from_snapshot(self, snapshot: cabc.Mapping[str, object]) -> None:
        """Seed previously persisted native-background holds once on startup.

        For example, restarting the collector retains persisted
        ``native_background`` holds across initial catalogue reconciliation
        until the live-status sweeper confirms whether each hold is still open.
        """
        if self.is_hydrated:
            return
        sessions = snapshot.get("sessions")
        if isinstance(sessions, list):
            for item in sessions:
                session_id = _hydrated_native_session_id(item)
                if session_id is not None:
                    self._native_background_sessions.add(session_id)
        self.is_hydrated = True

    @property
    def native_background_sessions(self) -> frozenset[str]:
        """Sessions currently confirmed with out-of-turn native work.

        Returns
        -------
        frozenset[str]
            Snapshot of session IDs with active machine presence while idle.
        """
        return frozenset(self._native_background_sessions)

    def update(self, lookup: BackgroundTaskLookup | None) -> None:
        """Apply available source sets without clearing unavailable sources."""
        if lookup is None:
            return
        if lookup.automation_available:
            self.automation_sessions = lookup.automation_sessions
        if lookup.schedule_available:
            self.schedule_sessions = lookup.schedule_sessions

    def update_native_background(self, session_id: str, *, is_active: bool) -> bool:
        """Update one session's native background-work flag and report changes.

        Returns
        -------
        bool
            ``True`` when the tracked membership for ``session_id`` changed.
        """
        was_active = session_id in self._native_background_sessions
        if is_active == was_active:
            return False
        if is_active:
            self._native_background_sessions.add(session_id)
        else:
            self._native_background_sessions.discard(session_id)
        return True

    def sources_for(self, session_id: str) -> list[str]:
        """Return active background-task source labels for one session.

        Returns
        -------
        list[str]
            Active source labels for ``session_id``.
        """
        return background_sources_for(
            session_id,
            automation_sessions=self.automation_sessions,
            schedule_sessions=self.schedule_sessions,
            native_background_sessions=self._native_background_sessions,
        )
