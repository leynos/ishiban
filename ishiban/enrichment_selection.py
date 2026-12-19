"""Select bounded collector enrichment pages over typed stored evidence.

``ishiban.activity_enrichment`` uses this module between storage reads and the
pure selectors in ``ishiban.enrichment_candidates``. ``catalogue_facts``
adapts Lody protocol catalogue rows into domain ``CatalogueFacts`` values, and
``EnrichmentCandidatePager`` reads the store snapshot, overlays legacy
``ishiban.enrichment_sidecar`` priority hints and validates projections through
``ishiban.storage.enrichment_projections``.

``EnrichmentCandidatePager.page`` is a stateless selection step: callers pass
explicit activity and recency start offsets and receive the bounded candidates
together with the next offsets. The caller owns offset advancement once the
sweep is committed, so selecting a page never mutates hidden rotation state.
"""

import dataclasses as dc
import typing as typ

from ishiban.domain import CatalogueFacts
from ishiban.enrichment_candidates import (
    MAX_RECENCY_PROBES,
    MAX_UNKNOWN_ACTIVITY_PROBES,
    RecencyCandidate,
    UnknownActivityCandidate,
    select_recency_candidates,
    select_unknown_activity_candidates,
)
from ishiban.enrichment_sidecar import sidecar_active_ids
from ishiban.storage.enrichment_projections import typed_enrichment_projections

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.protocol import RawSession
    from ishiban.storage import Store


@dc.dataclass(frozen=True, slots=True)
class EnrichmentPage:
    """One bounded activity-and-recency page and its next rotation offsets."""

    activity_candidates: tuple[UnknownActivityCandidate, ...]
    recency_candidates: tuple[RecencyCandidate, ...]
    next_activity_offset: int
    next_recency_offset: int


def catalogue_facts(
    sessions: cabc.Iterable[RawSession],
) -> tuple[CatalogueFacts, ...]:
    """Translate Lody catalogue rows into domain selection facts.

    For example, a wire ``status`` of ``idle`` becomes ``catalogue_idle=True``
    so pure selection never reads protocol structs.

    Returns
    -------
    tuple[CatalogueFacts, ...]
        Domain facts preserving catalogue order and parent links.
    """
    return tuple(
        CatalogueFacts(
            session_id=session.id,
            is_archived=session.is_archived,
            last_message_at=session.last_message_at,
            catalogue_idle=session.status is not None and session.status.type == "idle",
            parent_session_id=session.parent_session_id,
        )
        for session in sessions
    )


@dc.dataclass(frozen=True, slots=True)
class EnrichmentCandidatePager:
    """Select one bounded page without retaining rotation state."""

    store: Store

    async def page(
        self,
        catalogue: cabc.Sequence[CatalogueFacts],
        *,
        activity_start: int = 0,
        recency_start: int = 0,
    ) -> EnrichmentPage:
        """Select current unknown and family-recency candidates from storage.

        Returns
        -------
        EnrichmentPage
            Bounded page candidates and the next offsets for caller-owned
            rotation. Calling this method does not mutate pager state.
        """
        snapshot = await self.store.snapshot()
        raw_sessions = snapshot.get("sessions")
        if not isinstance(raw_sessions, list):
            return EnrichmentPage(
                (),
                (),
                activity_start + MAX_UNKNOWN_ACTIVITY_PROBES,
                recency_start + MAX_RECENCY_PROBES,
            )
        projections = [
            typ.cast("cabc.Mapping[str, object]", item)
            for item in raw_sessions
            if isinstance(item, dict)
        ]
        prioritized_ids = await sidecar_active_ids(self.store, projections)
        typed = typed_enrichment_projections(projections)
        activity = select_unknown_activity_candidates(
            typed,
            catalogue,
            prioritized_ids=prioritized_ids,
            start_at=activity_start,
        )
        recency = select_recency_candidates(typed, catalogue, start_at=recency_start)
        return EnrichmentPage(
            tuple(activity),
            tuple(recency),
            activity_start + MAX_UNKNOWN_ACTIVITY_PROBES,
            recency_start + MAX_RECENCY_PROBES,
        )
