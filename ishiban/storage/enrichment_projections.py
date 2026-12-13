"""Translate untrusted stored projections into typed enrichment selector facts."""

import typing as typ

from ishiban.enrichment_candidates import EnrichmentProjection
from ishiban.storage.projection_evidence import (
    projection_activity_watermark,
    projection_enrichment_fence,
    projection_message_revision,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc


def typed_enrichment_projections(
    projections: cabc.Iterable[cabc.Mapping[str, object]],
) -> list[EnrichmentProjection]:
    """Validate persisted rows once before pure candidate selection.

    For example, a row with a non-string ``sessionId`` is excluded.

    Returns
    -------
    list[EnrichmentProjection]
        Typed selection evidence in the same order as the stored rows.
    """
    selected: list[EnrichmentProjection] = []
    for projection in projections:
        session_id = projection.get("sessionId")
        if not isinstance(session_id, str):
            continue
        raw_state = projection.get("state")
        selected.append(
            EnrichmentProjection(
                session_id=session_id,
                is_removed=projection.get("removed") is True,
                state=raw_state if isinstance(raw_state, str) else None,
                is_archived=bool(projection.get("archived")),
                activity_watermark=projection_activity_watermark(projection) or 0,
                enrichment_fence=projection_enrichment_fence(projection),
                recency_checked=projection.get("recencyChecked") is True,
                recency_activity_event_id=projection.get("recencyActivityEventId"),
                has_checked_message_at="recencyCheckedMessageAt" in projection,
                checked_message_at=projection.get("recencyCheckedMessageAt"),
                stored_message_time_null=projection.get("lastMessageAt") is None,
                message_revision=projection_message_revision(projection),
            )
        )
    return selected
