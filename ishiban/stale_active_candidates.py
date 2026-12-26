"""Decide whether one stored session contradicts an idle catalogue row.

A stale-active candidate is a session whose stored projection is still
``running``, ``pending`` or ``waiting`` from an earlier collector generation,
while the latest Lody catalogue reports it idle. The two sources disagree, and
that difference is the only signal that a targeted re-read may clear the
stale projection.

``ishiban.quiet_selection`` applies the same evidence rule to choose sessions.
``stale_active_reconciler`` asks again here just before its read, because the
session may have changed while it waited for its turn.
"""

import dataclasses as dc

from ishiban.runtime_evidence import ProjectionEvidence, is_stale_active_projection


@dc.dataclass(frozen=True, slots=True)
class CandidateProjection:
    """Stored identity with typed runtime evidence for selection."""

    session_id: str
    evidence: ProjectionEvidence
    enrichment_fence_id: int


@dc.dataclass(frozen=True, slots=True)
class StaleActiveCandidate:
    """One stale active projection contradicted by an idle catalogue row."""

    session_id: str
    expected_activity_event_id: int
    expected_enrichment_fence_id: int


def stale_active_candidate(
    projection: CandidateProjection, *, generation: int
) -> StaleActiveCandidate | None:
    """Capture the write fences of a session that is still stale.

    For example, a projection from the current generation is not a candidate.

    Returns
    -------
    StaleActiveCandidate or None
        The evidence revisions that a guarded commit must match.
    """
    if not is_stale_active_projection(projection.evidence, generation=generation):
        return None
    return StaleActiveCandidate(
        session_id=projection.session_id,
        expected_activity_event_id=projection.evidence.activity_watermark or 0,
        expected_enrichment_fence_id=projection.enrichment_fence_id,
    )
