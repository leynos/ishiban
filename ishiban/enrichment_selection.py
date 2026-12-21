"""Select bounded collector enrichment pages over typed stored evidence.

``ishiban.activity_enrichment`` uses this module between storage reads and the
pure selectors in ``ishiban.enrichment_candidates``. ``catalogue_facts``
adapts discovered session rows into domain ``CatalogueFacts`` values, and
``EnrichmentCandidatePager`` reads the store snapshot, overlays legacy
``ishiban.enrichment_sidecar`` priority hints and validates projections through
``ishiban.storage.enrichment_projections``.

``EnrichmentCandidatePager.page`` is a stateless selection step: callers pass
explicit activity and recency start offsets and receive the bounded candidates
together with the next offsets. The caller owns offset advancement after the
selected sweep completes, so selecting a page never mutates hidden rotation
state. ``reselect_recency_candidates`` exposes the same stored-projection path
for recency selection after a quiet activity write.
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
from ishiban.session_registry import LEGACY_PROVIDER
from ishiban.storage.collector_boundary import storage_call
from ishiban.storage.enrichment_projections import typed_enrichment_projections

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.observation import DiscoveredSession
    from ishiban.storage import Store


@dc.dataclass(frozen=True, slots=True)
class EnrichmentPage:
    """One bounded activity-and-recency page and its next rotation offsets."""

    activity_candidates: tuple[UnknownActivityCandidate, ...]
    recency_candidates: tuple[RecencyCandidate, ...]
    next_activity_offset: int
    next_recency_offset: int


def catalogue_facts(
    sessions: cabc.Iterable[DiscoveredSession],
    *,
    prior: tuple[CatalogueFacts, ...] | None = None,
) -> tuple[CatalogueFacts, ...]:
    """Translate Lody catalogue rows into domain selection facts.

    For example, a discovered ``status`` of ``idle`` becomes ``catalogue_idle=True``
    so pure selection never reads protocol structs. Pass the previous tuple
    for partial discovery to update known members without admitting new ones.

    Returns
    -------
    tuple[CatalogueFacts, ...]
        Domain facts preserving catalogue order and parent links.
    """
    facts = tuple(
        CatalogueFacts(
            session_id=session.id,
            is_archived=session.is_archived,
            last_message_at=session.last_message_at,
            catalogue_idle=session.status is not None and session.status.type == "idle",
            parent_session_id=session.parent_session_id,
        )
        for session in sessions
    )
    if prior is None:
        return facts
    updates = {row.session_id: row for row in facts}
    return tuple(updates.get(row.session_id, row) for row in prior)


async def _snapshot_projections(
    store: Store,
) -> list[cabc.Mapping[str, object]] | None:
    """Read the current snapshot's session mappings or report an invalid shape.

    Returns
    -------
    list of Mapping or None
        Stored session mappings, or ``None`` when the snapshot has no usable
        session list.
    """
    snapshot = await storage_call(store.snapshot())
    raw_sessions = snapshot.get("sessions")
    if not isinstance(raw_sessions, list):
        return None
    return [
        typ.cast("cabc.Mapping[str, object]", item)
        for item in raw_sessions
        if isinstance(item, dict)
    ]


async def reselect_recency_candidates(
    store: Store,
    catalogue: cabc.Sequence[CatalogueFacts],
    *,
    recency_start: int = 0,
) -> tuple[RecencyCandidate, ...] | None:
    """Select recency candidates from a fresh snapshot after activity writes.

    Returns
    -------
    tuple of RecencyCandidate or None
        Bounded recency candidates, or ``None`` when the snapshot has no usable
        session list so the caller keeps its original page.
    """
    projections = await _snapshot_projections(store)
    if projections is None:
        return None
    return tuple(
        select_recency_candidates(
            typed_enrichment_projections(projections),
            catalogue,
            start_at=recency_start,
        )
    )


@dc.dataclass(frozen=True, slots=True)
class EnrichmentCandidatePager:
    """Select one bounded page without retaining rotation state."""

    store: Store
    activity_providers: frozenset[str] = frozenset({LEGACY_PROVIDER})

    def _activity_rows(
        self, rows: list[cabc.Mapping[str, object]]
    ) -> list[cabc.Mapping[str, object]]:
        """Exclude foreign or unsupported owners before prioritizing and paging.

        Returns
        -------
        list of Mapping
            For example, an injected worker skips legacy rows even when their
            public IDs would fill its entire first page.
        """
        return [
            row
            for row in rows
            if isinstance((owner := row.get("providerInstance", LEGACY_PROVIDER)), str)
            and owner in self.activity_providers
        ]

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
        projections = await _snapshot_projections(self.store)
        if projections is None:
            return EnrichmentPage(
                (),
                (),
                activity_start + MAX_UNKNOWN_ACTIVITY_PROBES,
                recency_start + MAX_RECENCY_PROBES,
            )
        eligible = self._activity_rows(projections)
        prioritized_ids = await sidecar_active_ids(self.store, eligible)
        ids = {
            key for row in eligible if isinstance((key := row.get("sessionId")), str)
        }
        typed = typed_enrichment_projections(projections)
        activity = select_unknown_activity_candidates(
            [row for row in typed if row.session_id in ids],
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
