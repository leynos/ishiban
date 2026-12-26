"""Select bounded family-recency pages over typed stored evidence.

``ishiban.activity_enrichment`` uses this module between storage reads and the
pure selector in ``ishiban.enrichment_candidates``. ``catalogue_facts`` adapts
discovered session rows into domain ``CatalogueFacts`` values, and
``recency_page`` reads the store snapshot and validates projections through
``ishiban.storage.enrichment_projections``.

``recency_page`` is a stateless selection step: callers pass an explicit start
offset and receive the bounded candidates together with the next offset. The
caller owns offset advancement after the selected sweep completes, so selecting
a page never mutates hidden rotation state.
"""

import dataclasses as dc
import typing as typ

from ishiban.domain import CatalogueFacts
from ishiban.enrichment_candidates import (
    MAX_RECENCY_PROBES,
    RecencyCandidate,
    select_recency_candidates,
)
from ishiban.storage.collector_boundary import storage_call
from ishiban.storage.enrichment_projections import typed_enrichment_projections

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.observation import DiscoveredSession
    from ishiban.storage import Store


@dc.dataclass(frozen=True, slots=True)
class RecencyPage:
    """One bounded recency page and its next rotation offset."""

    candidates: tuple[RecencyCandidate, ...]
    next_offset: int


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


async def recency_page(
    store: Store, catalogue: cabc.Sequence[CatalogueFacts], *, start_at: int = 0
) -> RecencyPage:
    """Select current family-recency candidates from storage.

    Returns
    -------
    RecencyPage
        Bounded candidates and the next offset for caller-owned rotation.
    """
    projections = await _snapshot_projections(store)
    candidates = select_recency_candidates(
        typed_enrichment_projections(projections or []), catalogue, start_at=start_at
    )
    return RecencyPage(tuple(candidates), start_at + MAX_RECENCY_PROBES)
