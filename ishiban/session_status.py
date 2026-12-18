"""Read bounded confirmed-idle status through the shared decoder."""

import typing as typ

import msgspec

from ishiban import diagnostics
from ishiban.enrichment_candidates import classify_confirmed_idle
from ishiban.lody import JsonReadOptions, read_json_value
from ishiban.protocol import ProtocolError
from ishiban.read_failure import read_failure_category
from ishiban.session_status_decode import decode_status_facts

if typ.TYPE_CHECKING:
    import asyncio
    import collections.abc as cabc

LOGGER = diagnostics.get_logger("ishiban.session_status")
LIVE_STATUS_DEADLINE_SECONDS = 20.0
LIVE_STATUS_MAX_BYTES = 1_048_576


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
    facts = decode_status_facts(raw, expected_session_id=expected_session_id)
    return None if facts is None else classify_confirmed_idle(facts)


async def _read_status(
    workspace: str,
    session_id: str,
    executable: str,
    *,
    read_value: cabc.Callable[[tuple[str, ...], JsonReadOptions], cabc.Awaitable[bytes]]
    | None = None,
) -> bytes:
    """Read one bounded status response for native or idle evidence.

    Returns
    -------
    bytes
        Complete JSON response within the status byte and time limits.
    """
    command = (
        executable,
        "session",
        "status",
        "--workspace",
        workspace,
        "--json",
        "--",
        session_id,
    )
    options = JsonReadOptions(
        max_bytes=LIVE_STATUS_MAX_BYTES,
        deadline_seconds=LIVE_STATUS_DEADLINE_SECONDS,
        allow_transport_logs=True,
        allow_array=False,
    )
    reader = read_json_value if read_value is None else read_value
    return await reader(command, options)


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
    except (OSError, TimeoutError, ProtocolError, msgspec.DecodeError) as error:
        LOGGER.warning(
            f"Confirmed idle status unavailable category={read_failure_category(error)}"
        )
        return None
    result = decode_confirmed_idle_status(raw, expected_session_id=session_id)
    if result is None:
        LOGGER.warning("Confirmed idle status unavailable category=unavailable")
    return result
