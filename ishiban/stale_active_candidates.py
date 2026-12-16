"""Select bounded stale-active candidates from stored and catalogue evidence.

A stale-active candidate is a session whose stored projection is still
``running``, ``pending`` or ``waiting`` from an earlier collector generation,
while the latest Lody catalogue row for that session reports ``idle``. These
two sources disagree, and the difference is the only signal that a targeted
re-read may clear the stale projection.

This module owns that selection as pure policy: it adapts validated catalogue
rows into ``IdleCatalogueRow`` values, joins them against the stored
``CandidateProjection`` rows, and returns ``StaleActiveCandidate`` values that
``stale_active_reconciler`` reads and commits. ``CandidatePlanner`` rotates the
starting offset across sweeps so an unavailable group of early rows cannot
starve later rows, then stably orders unarchived work first within each page.
"""

import dataclasses as dc
import typing as typ

from ishiban.background_policy import finite_timestamp
from ishiban.runtime_evidence import ProjectionEvidence, is_stale_active_projection

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.protocol import RawSession

MAX_STALE_ACTIVE_RECONCILES = 64


@dc.dataclass(frozen=True, slots=True)
class IdleCatalogueRow:
    """Validated identity, archive state, and recency for one idle row."""

    session_id: str
    is_archived: bool
    last_message_at: float


def idle_catalogue_rows(sessions: cabc.Sequence[RawSession]) -> list[IdleCatalogueRow]:
    """Adapt validated Lody idle rows to candidate selection inputs.

    Returns
    -------
    list[IdleCatalogueRow]
        Idle identities with finite recency and archive facts.
    """
    return [
        IdleCatalogueRow(
            row.id, row.is_archived, finite_timestamp(row.last_message_at) or 0.0
        )
        for row in sessions
        if row.status is not None and row.status.type == "idle"
    ]


@dc.dataclass(frozen=True, slots=True)
class CandidateProjection:
    """Stored identity with typed runtime evidence for selection."""

    session_id: str
    evidence: ProjectionEvidence


@dc.dataclass(frozen=True, slots=True)
class StaleActiveCandidate:
    """One stale active projection contradicted by an idle catalogue row."""

    session_id: str
    expected_activity_event_id: int
    is_archived: bool
    last_message_at: float


def ordered_stale_candidates(
    projections: cabc.Sequence[CandidateProjection],
    catalogue_sessions: cabc.Sequence[IdleCatalogueRow],
    *,
    generation: int,
) -> list[StaleActiveCandidate]:
    """Order every verified contradiction for a rotating bounded sweep.

    For example, an idle row with a current-generation projection is skipped.

    Returns
    -------
    list[StaleActiveCandidate]
        Unarchived candidates first, then most recent, then session ID.
    """
    idle_rows = {row.session_id: row for row in catalogue_sessions}
    candidates = [
        StaleActiveCandidate(
            session_id=projection.session_id,
            expected_activity_event_id=projection.evidence.activity_watermark or 0,
            is_archived=idle_rows[projection.session_id].is_archived,
            last_message_at=idle_rows[projection.session_id].last_message_at,
        )
        for projection in projections
        if projection.session_id in idle_rows
        and is_stale_active_projection(projection.evidence, generation=generation)
    ]
    candidates.sort(
        key=lambda item: (item.is_archived, -item.last_message_at, item.session_id)
    )
    return candidates


def select_stale_active_candidates(
    projections: cabc.Sequence[CandidateProjection],
    catalogue_sessions: cabc.Sequence[IdleCatalogueRow],
    *,
    generation: int,
) -> list[StaleActiveCandidate]:
    """Select the first bounded page of typed stale-active candidates.

    Returns
    -------
    list[StaleActiveCandidate]
        At most 64 currently eligible candidates.
    """
    return ordered_stale_candidates(
        projections, catalogue_sessions, generation=generation
    )[:MAX_STALE_ACTIVE_RECONCILES]


class CandidatePlanner:
    """Rotate candidate pages so unavailable early rows cannot starve later rows."""

    def __init__(self) -> None:
        """Start at the first sorted candidate."""
        self.offset = 0

    def advance_next_page(
        self,
        projections: cabc.Sequence[CandidateProjection],
        catalogue_sessions: cabc.Sequence[IdleCatalogueRow],
        *,
        generation: int,
    ) -> list[StaleActiveCandidate]:
        """Return and advance one bounded rotating candidate page.

        Returns
        -------
        list[StaleActiveCandidate]
            At most 64 candidates from the current sorted eligible set.
        """
        ordered = ordered_stale_candidates(
            projections, catalogue_sessions, generation=generation
        )
        if not ordered:
            return []
        start = self.offset % len(ordered)
        selected = (ordered[start:] + ordered[:start])[:MAX_STALE_ACTIVE_RECONCILES]
        self.offset += len(selected)
        # Rotation chooses membership; restore priority within this sweep so
        # an archived row never precedes selected unarchived work.
        selected.sort(key=lambda item: item.is_archived)
        return selected
