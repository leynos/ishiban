"""Read bounded confirmed-idle status as typed outcomes through the shared decoder.

Confirmed-idle probes verify whether a session whose catalogue row reports idle
still owns an active turn before collector enrichment or stale-active
reconciliation normalizes an orphaned running projection. The bounded Lody
transport lives here; ``ishiban.session_status_decode`` decodes identity-bound
facts and ``ishiban.enrichment_candidates`` applies the pure idle policy.

``read_confirmed_idle_status`` returns an ``IdleStatusOutcome`` whose confirmed
idle value is separate from a fixed failure category, so callers can tell a
contrary answer from a deadline, transport, protocol or unavailable read. It
logs only redacted categories and never includes session identifiers or
exception text.
"""

import dataclasses as dc
import typing as typ

import msgspec

from ishiban import diagnostics
from ishiban.domain import ConfirmedIdleFacts
from ishiban.enrichment_candidates import classify_confirmed_idle
from ishiban.lody import JsonReadOptions, read_json_value
from ishiban.protocol import ProtocolError
from ishiban.read_failure import ProbeFailureCategory, read_failure_category
from ishiban.session_status_decode import decode_status_facts_strict

if typ.TYPE_CHECKING:
    import asyncio
    import collections.abc as cabc

LOGGER = diagnostics.get_logger("ishiban.session_status")
LIVE_STATUS_DEADLINE_SECONDS = 20.0
LIVE_STATUS_MAX_BYTES = 1_048_576


@dc.dataclass(frozen=True, slots=True)
class IdleStatusOutcome:
    """One confirmed-idle decision or a fixed failure category without identities.

    ``is_idle`` is set only when a matching successful status response was
    decoded; otherwise ``failure_category`` names why the probe could not
    confirm idleness.
    """

    is_idle: bool | None = None
    failure_category: ProbeFailureCategory | None = None


def decode_confirmed_idle_status(
    raw: bytes, *, expected_session_id: str
) -> IdleStatusOutcome:
    """Decode whether ``lody session status --json`` reports no active turn.

    Malformed JSON is a ``protocol`` failure, while a valid frame that does not
    match the requested session or omits usable status is ``unavailable``.

    Returns
    -------
    IdleStatusOutcome
        ``is_idle=True`` for persisted idle without ``activeTurn``,
        ``is_idle=False`` for active or non-idle status, or a fixed
        ``failure_category`` when the payload cannot answer the question.
    """
    try:
        facts = decode_status_facts_strict(raw, expected_session_id=expected_session_id)
    except msgspec.DecodeError:
        return IdleStatusOutcome(failure_category="protocol")
    if facts is None:
        return IdleStatusOutcome(failure_category="unavailable")
    return IdleStatusOutcome(
        is_idle=classify_confirmed_idle(
            ConfirmedIdleFacts(
                persisted_state=facts.persisted_state,
                has_active_turn=facts.has_active_turn,
            )
        )
    )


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


def _log_unavailable(category: ProbeFailureCategory) -> None:
    """Record one redacted confirmed-idle failure category."""
    LOGGER.warning(f"Confirmed idle status unavailable category={category}")


async def read_confirmed_idle_status(
    workspace: str,
    session_id: str,
    executable: str = "lody",
    *,
    semaphore: asyncio.Semaphore | None = None,
) -> IdleStatusOutcome:
    """Query ``lody session status`` to verify whether a session has no active turn.

    Returns
    -------
    IdleStatusOutcome
        ``is_idle=True`` when confirmed idle with no active turn,
        ``is_idle=False`` when active or non-idle, or a fixed
        ``failure_category`` for transport, timeout, protocol or unavailable
        responses. Failures are explicit rather than encoded as ``None``.
    """
    try:
        if semaphore is None:
            raw = await _read_status(workspace, session_id, executable)
        else:
            async with semaphore:
                raw = await _read_status(workspace, session_id, executable)
    except (OSError, TimeoutError, ProtocolError, msgspec.DecodeError) as error:
        category = typ.cast("ProbeFailureCategory", read_failure_category(error))
        _log_unavailable(category)
        return IdleStatusOutcome(failure_category=category)
    outcome = decode_confirmed_idle_status(raw, expected_session_id=session_id)
    if outcome.failure_category is not None:
        _log_unavailable(outcome.failure_category)
    return outcome
