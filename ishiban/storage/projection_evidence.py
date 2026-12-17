"""Decode stored projection rows into typed evidence for stale-active policy.

The database keeps each session projection as JSON, so its fields may be
absent, boolean, or otherwise malformed. This adapter validates those rows and
returns typed ``ProjectionEvidence``, ``TargetedProjectionEvidence`` and
``CandidateProjection`` values. It performs no policy decisions itself: the
output feeds ``stale_active_candidates`` and the guarded store write, which
decide staleness and metadata retention from the typed facts alone.
"""

import typing as typ

from ishiban.runtime_evidence import ProjectionEvidence, TargetedProjectionEvidence
from ishiban.stale_active_candidates import CandidateProjection

if typ.TYPE_CHECKING:
    import collections.abc as cabc


def projection_activity_watermark(projection: cabc.Mapping[str, object]) -> int | None:
    """Decode the stored execution event ID without admitting boolean values.

    Returns
    -------
    int or None
        Valid integer watermark or ``None`` for malformed persistence data.
    """
    raw_watermark = projection.get("lastActivityEventId", 0)
    if isinstance(raw_watermark, bool) or not isinstance(raw_watermark, int):
        return None
    return raw_watermark


def projection_evidence(row: cabc.Mapping[str, object]) -> ProjectionEvidence:
    """Extract validated runtime facts from one stored projection.

    For example, a boolean watermark is rejected rather than treated as an
    integer execution event.

    Returns
    -------
    ProjectionEvidence
        The typed facts used by stale-active policy.
    """
    generation = row.get("lastEvidenceGeneration")
    state = row.get("state")
    return ProjectionEvidence(
        removed=row.get("removed") is True,
        state=state if isinstance(state, str) else "unknown",
        evidence_generation=generation
        if isinstance(generation, int) and not isinstance(generation, bool)
        else None,
        activity_watermark=projection_activity_watermark(row),
    )


def targeted_projection_evidence(
    row: cabc.Mapping[str, object],
) -> TargetedProjectionEvidence:
    """Decode saved metadata and latest-turn state for pure targeted policy.

    Returns
    -------
    TargetedProjectionEvidence
        Valid typed values; malformed optional metadata remains absent.
    """
    machine_id = row.get("machineId")
    title = row.get("title")
    archived = row.get("archived")
    latest_turn = row.get("latestTurn")
    turn = latest_turn if isinstance(latest_turn, dict) else {}
    turn_state = turn.get("state")
    turn_user_id = turn.get("userTurnId")
    return TargetedProjectionEvidence(
        machine_id=machine_id if isinstance(machine_id, str) else None,
        title=title if isinstance(title, str) else None,
        archived=archived if isinstance(archived, bool) else None,
        latest_turn_state=turn_state if isinstance(turn_state, str) else None,
        latest_turn_user_id=turn_user_id if isinstance(turn_user_id, str) else None,
    )


def candidate_projections(raw_sessions: object) -> list[CandidateProjection]:
    """Decode saved rows as typed candidate policy inputs.

    Returns
    -------
    list[CandidateProjection]
        Valid session identities paired with decoded evidence.
    """
    if not isinstance(raw_sessions, list):
        return []
    projections: list[CandidateProjection] = []
    for item in raw_sessions:
        if not isinstance(item, dict):
            continue
        session_id = item.get("sessionId")
        if isinstance(session_id, str):
            row = typ.cast("cabc.Mapping[str, object]", item)
            projections.append(
                CandidateProjection(session_id, projection_evidence(row))
            )
    return projections


def snapshot_candidate_projections(
    snapshot: cabc.Mapping[str, object],
) -> list[CandidateProjection]:
    """Decode one public snapshot's session rows into typed candidates.

    Returns
    -------
    list[CandidateProjection]
        Valid session identities paired with decoded evidence.

    Raises
    ------
    TypeError
        If the snapshot's ``sessions`` field is not a list.
    """
    raw_sessions = snapshot.get("sessions")
    if not isinstance(raw_sessions, list):
        message = "Malformed store snapshot: sessions must be a list."
        raise TypeError(message)
    return candidate_projections(raw_sessions)
