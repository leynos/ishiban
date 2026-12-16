"""Page collector enrichment candidates over typed stored evidence."""

import typing as typ

from ishiban.enrichment_candidates import (
    MAX_RECENCY_PROBES,
    MAX_UNKNOWN_ACTIVITY_PROBES,
    EnrichmentProjection,
    RecencyCandidate,
    UnknownActivityCandidate,
    select_recency_candidates,
    select_unknown_activity_candidates,
)
from ishiban.enrichment_sidecar import sidecar_active_ids
from ishiban.runtime_evidence import CATALOGUE_ACTIVITY_TARGETS
from ishiban.storage.enrichment_projections import typed_enrichment_projections

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.protocol import RawSession
    from ishiban.storage import Store


# Two workers can finish one pair of probes together. Keep a rotating
# pair even if the latest running sessions repeatedly time out.
_POLL_PAIR = 2


def _polling_activity(
    projections: list[EnrichmentProjection],
    catalogue: cabc.Sequence[RawSession],
    rotating: list[UnknownActivityCandidate],
    start_at: int,
) -> list[UnknownActivityCandidate]:
    """Give newly active sessions a turn alongside ordinary backfill.

    Returns
    -------
    list[UnknownActivityCandidate]
        Up to two active candidates followed by one rotating pair, with
        overlapping sessions read only once.
    """
    active = {
        row.id
        for row in catalogue
        if not row.is_archived
        and row.status is not None
        and row.status.type in CATALOGUE_ACTIVITY_TARGETS
    }
    urgent = select_unknown_activity_candidates(
        [row for row in projections if row.session_id in active],
        catalogue,
        start_at=start_at,
    )[:_POLL_PAIR]
    return list(dict.fromkeys([*urgent, *rotating[:_POLL_PAIR]]))


class EnrichmentCandidatePager:
    """Rotate two bounded pages without coupling selection to sweep execution."""

    def __init__(self, store: Store) -> None:
        """Keep independent rotation offsets for one collector lifetime."""
        self.store = store
        self.activity_offset = 0
        self.recency_page = range(0)

    async def page(
        self, catalogue: cabc.Sequence[RawSession]
    ) -> tuple[list[UnknownActivityCandidate], list[RecencyCandidate]]:
        """Select current unknown and family-recency candidates from storage.

        Returns
        -------
        tuple[list[UnknownActivityCandidate], list[RecencyCandidate]]
            Bounded rotating pages for one collector sweep.
        """
        snapshot = await self.store.snapshot()
        raw_sessions = snapshot.get("sessions")
        if not isinstance(raw_sessions, list):
            return [], []
        projections = [
            typ.cast("cabc.Mapping[str, object]", item)
            for item in raw_sessions
            if isinstance(item, dict)
        ]
        typed = typed_enrichment_projections(projections)
        activity = select_unknown_activity_candidates(
            typed,
            catalogue,
            prioritized_ids=await sidecar_active_ids(self.store, projections),
            start_at=self.activity_offset,
        )
        health = snapshot.get("collector")
        polling = isinstance(health, dict) and health.get("state") == "disconnected"
        if polling:
            activity = _polling_activity(
                typed, catalogue, activity, self.activity_offset
            )
        self.activity_offset += _POLL_PAIR if polling else MAX_UNKNOWN_ACTIVITY_PROBES
        start = self.recency_page.stop
        limit = _POLL_PAIR if polling else MAX_RECENCY_PROBES
        self.recency_page = range(start, start + limit)
        recency = select_recency_candidates(typed, catalogue, start_at=start)
        return activity, recency[:limit]
