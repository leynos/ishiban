"""Bounded read-only ``lody session status --json`` reader and decoders."""

import typing as typ

import msgspec

from ishiban.lody import JsonReadOptions, read_json_value
from ishiban.protocol import ProtocolError

if typ.TYPE_CHECKING:
    import asyncio
    import collections.abc as cabc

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
    """Classify one ``lody session status --json`` payload for background work.

    Returns
    -------
    bool or None
        ``True`` when the session is persisted idle with machine-reported
        running presence and no active turn, ``False`` when confirmed inactive
        or running a normal turn, or ``None`` when the response is unusable.
    """
    payload = _decode_valid_status(raw, expected_session_id=expected_session_id)
    if payload is None:
        return None
    if payload.status is None or payload.status.type is None:
        return None
    if payload.active_turn is not None or payload.status.type != "idle":
        return False
    live = payload.live_status
    if live is None:
        return None
    if (live.state, live.source) == ("running", "machine"):
        return True
    return False if live.state in {"unknown", "idle"} else None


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


async def _read_status_decoded(
    workspace: str,
    session_id: str,
    executable: str,
    decoder: cabc.Callable[[bytes], bool | None],
) -> bool | None:
    """Run bounded ``lody session status --json`` and apply one typed decoder.

    Returns
    -------
    bool or None
        Decoded boolean status, or ``None`` on CLI, protocol, or decode error.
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
        return decoder(raw)
    except OSError, TimeoutError, ProtocolError, msgspec.DecodeError:
        return None


async def read_native_background_status(
    workspace: str,
    session_id: str,
    executable: str = "lody",
) -> bool | None:
    """Query one session's live status via the public Lody CLI within bounds.

    Returns
    -------
    bool or None
        Confirmed native background-work flag, or ``None`` on probe failure.
    """
    return await _read_status_decoded(
        workspace,
        session_id,
        executable,
        lambda raw: decode_native_background_status(
            raw, expected_session_id=session_id
        ),
    )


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
    coro = _read_status_decoded(
        workspace,
        session_id,
        executable,
        lambda raw: decode_confirmed_idle_status(raw, expected_session_id=session_id),
    )
    if semaphore is None:
        return await coro
    async with semaphore:
        return await coro
