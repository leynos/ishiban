"""Decode persisted projection keys for typed stale-active policy."""

import typing as typ

from ishiban.runtime_evidence import ProjectionEvidence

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
