"""Select and rotate bounded stale-active catalogue contradictions."""

import dataclasses as dc
import typing as typ

from ishiban.background_policy import finite_timestamp
from ishiban.runtime_evidence import (
    CATALOGUE_ACTIVITY_TARGETS,
    ProjectionEvidence,
    is_stale_active_projection,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.protocol import RawSession

MAX_STALE_ACTIVE_RECONCILES = 64


@dc.dataclass(frozen=True, slots=True)
class ActivityCatalogueRow:
    """Validated identity, archive state, and recency for one catalogue row."""

    session_id: str
    is_archived: bool
    last_message_at: float
    catalogue_target: str | None = None


def activity_catalogue_rows(
    sessions: cabc.Sequence[RawSession],
) -> list[ActivityCatalogueRow]:
    """Adapt validated Lody activity rows to candidate selection inputs.

    Returns
    -------
    list[ActivityCatalogueRow]
        Eligible identities with finite recency and archive facts.
    """
    return [
        ActivityCatalogueRow(
            row.id,
            row.is_archived,
            finite_timestamp(row.last_message_at) or 0.0,
            catalogue_target=CATALOGUE_ACTIVITY_TARGETS.get(row.status.type or ""),
        )
        for row in sessions
        if row.status is not None
        and (
            row.status.type == "idle"
            or (row.status.type in CATALOGUE_ACTIVITY_TARGETS and not row.is_archived)
        )
    ]


@dc.dataclass(frozen=True, slots=True)
class CandidateProjection:
    """Stored identity with typed runtime evidence for selection."""

    session_id: str
    evidence: ProjectionEvidence


@dc.dataclass(frozen=True, slots=True)
class StaleActiveCandidate:
    """One activity projection contradicted by the catalogue."""

    session_id: str
    expected_activity_event_id: int
    is_archived: bool
    last_message_at: float
    catalogue_target: str | None = None


def ordered_stale_candidates(
    projections: cabc.Sequence[CandidateProjection],
    catalogue_sessions: cabc.Sequence[ActivityCatalogueRow],
    *,
    generation: int,
    disconnected: bool = False,
) -> list[StaleActiveCandidate]:
    """Order every verified contradiction for a rotating bounded sweep.

    For example, an idle row with a current-generation projection is skipped.

    Returns
    -------
    list[StaleActiveCandidate]
        Unarchived candidates first, then most recent, then session ID.
    """
    catalogue = {row.session_id: row for row in catalogue_sessions}
    candidates = [
        StaleActiveCandidate(
            session_id=projection.session_id,
            catalogue_target=catalogue[projection.session_id].catalogue_target,
            expected_activity_event_id=projection.evidence.activity_watermark or 0,
            is_archived=catalogue[projection.session_id].is_archived,
            last_message_at=catalogue[projection.session_id].last_message_at,
        )
        for projection in projections
        if projection.session_id in catalogue
        and is_stale_active_projection(
            projection.evidence,
            generation=None if disconnected else generation,
            catalogue_target=catalogue[projection.session_id].catalogue_target,
        )
    ]
    candidates.sort(
        key=lambda item: (item.is_archived, -item.last_message_at, item.session_id)
    )
    return candidates


def select_stale_active_candidates(
    projections: cabc.Sequence[CandidateProjection],
    catalogue_sessions: cabc.Sequence[ActivityCatalogueRow],
    *,
    generation: int,
    disconnected: bool = False,
) -> list[StaleActiveCandidate]:
    """Select the first bounded page of typed stale-active candidates.

    Returns
    -------
    list[StaleActiveCandidate]
        At most 64 currently eligible candidates.
    """
    return ordered_stale_candidates(
        projections,
        catalogue_sessions,
        generation=generation,
        disconnected=disconnected,
    )[:MAX_STALE_ACTIVE_RECONCILES]


class CandidatePlanner:
    """Rotate candidate pages so unavailable early rows cannot starve later rows."""

    def __init__(self) -> None:
        """Start at the first sorted candidate."""
        self.offset = 0
        self._pending: dict[str, int] = {}

    def note_attempt(self, session_id: str) -> None:
        """Retire a started read, e.g. even if its result is unavailable."""
        self._pending.pop(session_id, None)

    def take_next_page(
        self,
        projections: cabc.Sequence[CandidateProjection],
        catalogue_sessions: cabc.Sequence[ActivityCatalogueRow],
        *,
        generation: int,
        disconnected: bool = False,
    ) -> list[StaleActiveCandidate]:
        """Return and advance one bounded rotating candidate page.

        Returns
        -------
        list[StaleActiveCandidate]
            At most 64 candidates from the current sorted eligible set.
        """
        ordered = ordered_stale_candidates(
            projections,
            catalogue_sessions,
            generation=generation,
            disconnected=disconnected,
        )
        if not ordered:
            self._pending.clear()
            return []
        start = self.offset % len(ordered)
        selected = (ordered[start:] + ordered[:start])[:MAX_STALE_ACTIVE_RECONCILES]
        self.offset += len(selected)
        # Rotation chooses membership; restore priority within this sweep so
        # an archived row never precedes selected unarchived work.
        # A new catalogue can retire the queue before a full page starts.
        # Carry only its order, never its stale evidence or permission to read.
        selected.sort(
            key=lambda item: (
                item.is_archived,
                self._pending.get(item.session_id, MAX_STALE_ACTIVE_RECONCILES),
            )
        )
        self._pending = {item.session_id: index for index, item in enumerate(selected)}
        return selected
