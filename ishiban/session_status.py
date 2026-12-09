"""Bounded read-only ``lody session status --json`` reader and decoders."""

import logging
import typing as typ

import msgspec

from ishiban.background_diagnostics import warn_probe_failure
from ishiban.background_policy import NativeStatusFacts, classify_native_background
from ishiban.lody import JsonReadOptions, read_json_value
from ishiban.protocol import ProtocolError
from ishiban.read_failure import read_failure_category

if typ.TYPE_CHECKING:
    import asyncio
    import collections.abc as cabc

LOGGER = logging.getLogger(__name__)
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


def _decode_valid_status(
    raw: bytes, *, expected_session_id: str
) -> _SessionStatusResponse | None:
    """Decode a status response only when ``ok`` and ``sessionId`` match.

    Returns
    -------
    _SessionStatusResponse or None
        Validated status payload, or ``None`` when negative or mismatched.
    """
    payload = msgspec.json.decode(raw, type=_SessionStatusResponse)
    if not payload.ok or payload.session_id != expected_session_id:
        return None
    return payload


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
    payload = _decode_valid_status(raw, expected_session_id=expected_session_id)
    if payload is None:
        return None
    return classify_native_background(
        NativeStatusFacts(
            persisted_state=payload.status.type if payload.status else None,
            live_state=payload.live_status.state if payload.live_status else None,
            live_source=payload.live_status.source if payload.live_status else None,
            has_active_turn=payload.active_turn is not None,
        )
    )


def decode_confirmed_idle_status(
    raw: bytes, *, expected_session_id: str
) -> bool | None:
    """Confirm whether ``lody session status --json`` reports no active turn.

    Returns
    -------
    bool or None
        ``True`` when persisted idle with no ``activeTurn``, ``False`` when
        active or non-idle, or ``None`` when unusable.
    """
    payload = _decode_valid_status(raw, expected_session_id=expected_session_id)
    if payload is None:
        return None
    if payload.active_turn is not None:
        return False
    return payload.status is not None and payload.status.type == "idle"


async def _read_status(workspace: str, session_id: str, executable: str) -> bytes:
    """Read one bounded status response for either status classifier.

    Returns
    -------
    bytes
        Complete JSON response within the status byte and time limits.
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
    return await read_json_value(command, options)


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
    try:
        raw = await _read_status(workspace, session_id, executable)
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


async def read_confirmed_idle_status(
    workspace: str,
    session_id: str,
    executable: str = "lody",
    *,
    semaphore: asyncio.Semaphore | None = None,
) -> bool | None:
    """Query ``lody session status`` to verify whether a session has no active turn.

    Returns
    -------
    bool or None
        ``True`` when confirmed idle with no active turn, ``False`` when active,
        or ``None`` when the status probe could not be decoded.
    """
    try:
        if semaphore is None:
            raw = await _read_status(workspace, session_id, executable)
        else:
            async with semaphore:
                raw = await _read_status(workspace, session_id, executable)
        return decode_confirmed_idle_status(raw, expected_session_id=session_id)
    except OSError, TimeoutError, ProtocolError, msgspec.DecodeError:
        return None
