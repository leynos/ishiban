"""Decode and read bounded native Lody status as typed probe outcomes.

``ishiban.background_policy`` classifies verified machine presence. The
``ishiban.native_sweep_batch`` caller aggregates fixed failure categories,
while direct callers receive a bounded warning and a boolean result.
"""

import dataclasses as dc
import logging
import typing as typ

import msgspec

from ishiban.background_policy import NativeStatusFacts, classify_native_background
from ishiban.lody import JsonReadOptions, read_json_value
from ishiban.protocol import ProtocolError
from ishiban.read_failure import read_failure_category

LOGGER = logging.getLogger("ishiban.live_background_probe")

LIVE_STATUS_DEADLINE_SECONDS = 20.0
LIVE_STATUS_MAX_BYTES = 1_048_576
type ProbeFailureCategory = typ.Literal["deadline", "protocol", "cli", "unavailable"]


@dc.dataclass(frozen=True, slots=True)
class NativeStatusOutcome:
    """One verified status or a fixed failure category without identities."""

    status: bool | None = None
    failure_category: ProbeFailureCategory | None = None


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
) -> bool | None:
    """Query one session's live status via the public Lody CLI within bounds.

    Direct reads log a fixed category. Scheduled sweeps use the typed outcome
    reader and aggregate categories without per-session warnings.

    Returns
    -------
    bool or None
        Confirmed native background-work flag, or ``None`` on probe failure.
    """
    outcome = await read_native_status_outcome(workspace, session_id, executable)
    if outcome.failure_category is not None:
        LOGGER.warning(
            "Background probe unavailable source=native category=%s",
            outcome.failure_category,
        )
    return outcome.status


async def read_native_status_outcome(
    workspace: str, session_id: str, executable: str = "lody"
) -> NativeStatusOutcome:
    """Read one bounded native status without logging session-specific failures.

    Returns
    -------
    NativeStatusOutcome
        Verified membership or a fixed failure category.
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
        return NativeStatusOutcome(
            failure_category=typ.cast(
                "ProbeFailureCategory", read_failure_category(error)
            )
        )
    if result is None:
        return NativeStatusOutcome(failure_category="unavailable")
    return NativeStatusOutcome(status=result)


def _status_outcome(*, value: NativeStatusOutcome | bool | None) -> NativeStatusOutcome:
    """Adapt injected legacy readers to the typed batch outcome contract.

    Returns
    -------
    NativeStatusOutcome
        Verified membership or unavailable injected evidence.
    """
    if isinstance(value, NativeStatusOutcome):
        return value
    if value is None:
        return NativeStatusOutcome(failure_category="unavailable")
    return NativeStatusOutcome(status=value)
