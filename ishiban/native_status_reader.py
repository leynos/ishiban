"""Decode and read bounded native Lody status as typed probe outcomes.

``ishiban.background_policy`` classifies verified machine presence, and this
read boundary translates Lody's wire payload into that domain policy.
``ishiban.native_sweep_batch`` is the only caller of
``read_native_status_outcome`` and owns the aggregate warning for each fixed
failure category, so this module never logs per-session failure detail.
"""

import dataclasses as dc
import typing as typ

import msgspec

from ishiban.background_policy import NativeStatusFacts, classify_native_background
from ishiban.lody import read_json_value
from ishiban.protocol import ProtocolError
from ishiban.read_failure import read_failure_category
from ishiban.session_status import _read_status
from ishiban.session_status_decode import decode_status_facts_strict

type ProbeFailureCategory = typ.Literal["deadline", "protocol", "cli", "unavailable"]


@dc.dataclass(frozen=True, slots=True)
class NativeStatusOutcome:
    """One verified status or a fixed failure category without identities."""

    status: bool | None = None
    failure_category: ProbeFailureCategory | None = None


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
    facts = decode_status_facts_strict(raw, expected_session_id=expected_session_id)
    if facts is None:
        return None
    return classify_native_background(
        NativeStatusFacts(
            persisted_state=facts.persisted_state,
            live_state=facts.live_state,
            live_source=facts.live_source,
            has_active_turn=facts.has_active_turn,
        )
    )


async def read_native_status_outcome(
    workspace: str, session_id: str, executable: str = "lody"
) -> NativeStatusOutcome:
    """Read one bounded native status without logging session-specific failures.

    The bounded sweep batch owns failure logging, so a direct read returns its
    fixed category to the caller instead of emitting a per-session warning.

    Returns
    -------
    NativeStatusOutcome
        Verified membership or a fixed failure category.
    """
    try:
        raw = await _read_status(
            workspace, session_id, executable, read_value=read_json_value
        )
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
