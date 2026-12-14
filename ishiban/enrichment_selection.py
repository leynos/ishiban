"""Page collector enrichment candidates over typed stored evidence."""

import typing as typ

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


class EnrichmentCandidatePager:
    """Rotate two bounded pages without coupling selection to sweep execution."""

    def __init__(self, store: Store) -> None:
        """Keep independent rotation offsets for one collector lifetime."""
        self.store = store
        self.activity_offset = 0
        self.recency_offset = 0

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
        prioritized_ids = await sidecar_active_ids(self.store, projections)
        typed = typed_enrichment_projections(projections)
        activity = select_unknown_activity_candidates(
            typed,
            catalogue,
            prioritized_ids=prioritized_ids,
            start_at=self.activity_offset,
        )
        recency = select_recency_candidates(
            typed, catalogue, start_at=self.recency_offset
        )
        self.activity_offset += MAX_UNKNOWN_ACTIVITY_PROBES
        self.recency_offset += MAX_RECENCY_PROBES
        return activity, recency
