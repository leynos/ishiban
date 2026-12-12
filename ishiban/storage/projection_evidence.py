"""Decode persisted projection keys for typed stale-active policy."""

import typing as typ

from ishiban.runtime_evidence import ProjectionEvidence, TargetedProjectionEvidence
from ishiban.stale_active_candidates import CandidateProjection

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.domain import ObservedSession


def is_present_projection[Projection: cabc.Mapping[str, object]](
    projection: Projection | None,
) -> typ.TypeGuard[Projection]:
    """Admit a stored projection that exists and has not been removed.

    Returns
    -------
    TypeGuard[Projection]
        Whether a guarded storage writer may use this projection.
    """
    return projection is not None and projection.get("removed") is not True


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


def would_erase_failed_turn(
    observed: ObservedSession, previous: cabc.Mapping[str, object]
) -> bool:
    """Reject a targeted read that omits a previously proven failed turn.

    For example, a synced idle result without a latest turn cannot erase a
    stored failed latest turn.

    Returns
    -------
    bool
        Whether the old failed turn lacks a replacement in the observation.
    """
    if observed.latest_turn is not None:
        return False
    previous_turn = previous.get("latestTurn")
    return isinstance(previous_turn, dict) and previous_turn.get("state") == "failed"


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
    turn_state = latest_turn.get("state") if isinstance(latest_turn, dict) else None
    return TargetedProjectionEvidence(
        machine_id=machine_id if isinstance(machine_id, str) else None,
        title=title if isinstance(title, str) else None,
        archived=archived if isinstance(archived, bool) else None,
        latest_turn_state=turn_state if isinstance(turn_state, str) else None,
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
