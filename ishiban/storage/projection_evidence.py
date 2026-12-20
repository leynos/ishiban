"""Decode stored projection rows into typed evidence for guarded collector writes.

The database keeps each session projection as JSON, so its fields may be
absent, boolean, or otherwise malformed. This adapter validates those rows and
returns typed ``ProjectionEvidence``, ``TargetedProjectionEvidence`` and
``CandidateProjection`` values, and decodes the private enrichment fences. It
performs no policy decisions itself: the output feeds ``stale_active_candidates``
and the guarded store writers, which decide staleness, metadata retention and
fence equality from the typed facts alone.
"""

import typing as typ

import msgspec

from ishiban.domain import ExecutionBasis, Turn
from ishiban.runtime_evidence import (
    ExecutionFacts,
    ProjectionEvidence,
    RecencyUpdate,
    TargetedProjectionEvidence,
    quiet_activity_invalidates_recency,
)
from ishiban.stale_active_candidates import CandidateProjection

ENRICHMENT_FENCE_KEY = "_enrichmentEvidenceEventId"
MESSAGE_EVIDENCE_REVISION_KEY = "_messageEvidenceRevision"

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


def projection_enrichment_fence(projection: cabc.Mapping[str, object]) -> int:
    """Read the private execution fence without changing ADR 004's watermark.

    Returns
    -------
    int
        The latest validated private or public execution event ID.
    """
    public = projection_activity_watermark(projection) or 0
    private = projection.get(ENRICHMENT_FENCE_KEY)
    match private:
        case bool():
            return public
        case int() if private >= 0:
            return max(public, private)
        case _:
            return public


def projection_message_revision(projection: cabc.Mapping[str, object]) -> int:
    """Read the private revision that changes with stored message evidence.

    Returns
    -------
    int
        A non-negative revision, or zero for a legacy projection.
    """
    revision = projection.get(MESSAGE_EVIDENCE_REVISION_KEY)
    match revision:
        case bool():
            return 0
        case int() if revision >= 0:
            return revision
        case _:
            return 0


def execution_basis(row: dict[str, object] | None) -> ExecutionBasis | None:
    """Capture both revisions before dispatching a native probe.

    Returns
    -------
    ExecutionBasis or None
        For example, a removed row cannot authorize a native publication.
    """
    if not is_present_projection(row):
        return None
    key = row.get("sessionId")
    watermark = projection_activity_watermark(row)
    if not isinstance(key, str) or watermark is None:
        return None
    return ExecutionBasis(key, watermark, projection_enrichment_fence(row))


def at_expected_enrichment_fence(
    projection: dict[str, object] | None,
    expected_activity_event_id: int,
    expected_enrichment_fence_id: int | None,
) -> dict[str, object] | None:
    """Keep a present projection only when both read-time fences still match.

    Returns
    -------
    dict[str, object] or None
        A current projection, or none after public or private execution moves.
    """
    if not is_present_projection(projection):
        return None
    if projection_activity_watermark(projection) != expected_activity_event_id:
        return None
    expected = (
        expected_activity_event_id
        if expected_enrichment_fence_id is None
        else expected_enrichment_fence_id
    )
    return projection if projection_enrichment_fence(projection) == expected else None


def _decode_projection_turn(value: object) -> tuple[Turn | None, bool]:
    """Decode one stored turn, reporting whether its stored shape was malformed.

    Returns
    -------
    tuple of Turn or None and bool
        Decoded turn, or ``None`` when absent or malformed, paired with a
        malformed-shape marker.
    """
    if value is None:
        return None, False
    if not isinstance(value, dict):
        return None, True
    try:
        return msgspec.convert(value, type=Turn), False
    except msgspec.ValidationError, TypeError:
        return None, True


def _decode_projection_turns(value: object) -> tuple[tuple[Turn, ...], bool]:
    """Decode stored active turns while retaining a malformed marker.

    Returns
    -------
    tuple of tuple of Turn and bool
        Successfully decoded turns in stored order, plus whether any stored
        list item or the list itself was malformed.
    """
    if not isinstance(value, list):
        return (), True
    turns: list[Turn] = []
    malformed = False
    for item in value:
        decoded, is_malformed = _decode_projection_turn(item)
        malformed = malformed or is_malformed
        if decoded is not None:
            turns.append(decoded)
    return tuple(turns), malformed


def projection_execution_facts(
    projection: cabc.Mapping[str, object],
) -> ExecutionFacts:
    """Translate stored execution fields into typed comparison facts.

    For example, an absent state or malformed active turn remains distinct
    from valid observed execution so the guard can still advance the fence.

    Returns
    -------
    ExecutionFacts
        Typed state, latest turn and active turns from one stored projection.
    """
    raw_state = projection.get("state")
    latest_turn, latest_malformed = _decode_projection_turn(
        projection.get("latestTurn")
    )
    active_turns, active_malformed = _decode_projection_turns(
        projection.get("activeTurns")
    )
    return ExecutionFacts(
        state=raw_state if isinstance(raw_state, str) else None,
        latest_turn=latest_turn,
        active_turns=active_turns,
        has_malformed_turn_facts=latest_malformed or active_malformed,
    )


def changed_unknown_execution(
    observed: ObservedSession,
    previous: cabc.Mapping[str, object] | None,
    current: cabc.Mapping[str, object],
) -> bool:
    """Fence only persisted unknown observations that replace execution facts.

    Returns
    -------
    bool
        Whether the private fence must advance on this journal event.
    """
    previous_facts = (
        ExecutionFacts(None, None, (), has_malformed_turn_facts=True)
        if previous is None
        else projection_execution_facts(previous)
    )
    return (
        observed.source == "persisted"
        and observed.state == "unknown"
        and quiet_activity_invalidates_recency(
            previous_facts, projection_execution_facts(current)
        )
    )


def recency_message_basis_matches(
    projection: cabc.Mapping[str, object], update: RecencyUpdate
) -> bool:
    """Accept a show result only for its captured stored message-time basis.

    An older projection without the key remains eligible. A direct caller
    without a captured basis can perform its first check against null, but a
    previously checked timestamp proves that a later null needs a fresh read.

    Returns
    -------
    bool
        Whether the stored message time still admits this recency result.
    """
    if "lastMessageAt" not in projection:
        return True
    current = projection["lastMessageAt"]
    if current is not None:
        return current == update.message_at
    if update.expected_stored_message_time_null is not None:
        return update.expected_stored_message_time_null
    return projection.get("recencyCheckedMessageAt") is None


def recency_message_revision_matches(
    projection: cabc.Mapping[str, object], update: RecencyUpdate
) -> bool:
    """Reject a show result after message time changed and returned to its old value.

    Returns
    -------
    bool
        Whether the captured private revision still matches, or the legacy
        caller supplied no revision.
    """
    return (
        update.expected_message_evidence_revision is None
        or projection_message_revision(projection)
        == update.expected_message_evidence_revision
    )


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
                CandidateProjection(
                    session_id,
                    projection_evidence(row),
                    projection_enrichment_fence(row),
                )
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
