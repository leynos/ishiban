"""Decode identity-bound Lody status frames without transport or policy effects."""

import dataclasses as dc

import msgspec


class _PersistedStatus(msgspec.Struct, rename="camel"):
    """Persisted status object returned by Lody."""

    type: str | None = None


class _LiveStatus(msgspec.Struct, rename="camel"):
    """Machine live-status block returned by Lody."""

    state: str | None = None
    source: str | None = None


class _SessionStatusResponse(msgspec.Struct, rename="camel"):
    """Minimal validated fields from a status response."""

    ok: bool = False
    session_id: str = ""
    status: _PersistedStatus | None = None
    live_status: _LiveStatus | None = None
    active_turn: object | None = None


@dc.dataclass(frozen=True, slots=True)
class StatusFacts:
    """Validated status facts with no Lody envelope or transport ownership."""

    persisted_state: str | None
    live_state: str | None
    live_source: str | None
    has_active_turn: bool


def _facts_from_payload(
    payload: _SessionStatusResponse, expected_session_id: str
) -> StatusFacts | None:
    """Extract validated facts from one decoded status frame.

    Returns
    -------
    StatusFacts or None
        Fields for a matching successful response, else None.
    """
    if not payload.ok or payload.session_id != expected_session_id:
        return None
    status = payload.status
    if status is None or status.type is None:
        return None
    return StatusFacts(
        persisted_state=status.type,
        live_state=payload.live_status.state if payload.live_status else None,
        live_source=payload.live_status.source if payload.live_status else None,
        has_active_turn=payload.active_turn is not None,
    )


def decode_status_facts_strict(
    raw: bytes, *, expected_session_id: str
) -> StatusFacts | None:
    """Decode one status frame, raising ``msgspec.DecodeError`` if malformed.

    Native status reads use this entry point so a malformed payload is
    reported as a protocol failure instead of an unavailable response.

    Returns
    -------
    StatusFacts or None
        Validated fields for a matching successful response, else None.
        Malformed JSON propagates ``msgspec.DecodeError`` to the reader.
    """
    payload = msgspec.json.decode(raw, type=_SessionStatusResponse)
    return _facts_from_payload(payload, expected_session_id)


def decode_status_facts(raw: bytes, *, expected_session_id: str) -> StatusFacts | None:
    """Decode a matching successful status frame, or return unavailable facts.

    For example, malformed JSON and a foreign ``sessionId`` both return None.

    Returns
    -------
    StatusFacts or None
        Validated fields for a matching successful response.
    """
    try:
        return decode_status_facts_strict(raw, expected_session_id=expected_session_id)
    except msgspec.DecodeError:
        return None
