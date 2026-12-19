"""Translate untrusted stored projections into typed enrichment selector facts.

``ishiban.enrichment_selection`` and ``ishiban.enrichment_sweep`` call
``typed_enrichment_projections`` before pure selection. The adapter validates
each row and reuses the storage-owned evidence decoders in
``ishiban.storage.projection_evidence`` so malformed legacy values never reach
``ishiban.enrichment_candidates``. It performs no writes or policy decisions.
"""

import math
import typing as typ

from ishiban.enrichment_candidates import EnrichmentProjection
from ishiban.storage.projection_evidence import (
    projection_activity_watermark,
    projection_enrichment_fence,
    projection_message_revision,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc


def _recency_activity_event_id(projection: cabc.Mapping[str, object]) -> int | None:
    """Decode the stored recency execution watermark, rejecting malformed values.

    Returns
    -------
    int or None
        Non-negative integer event ID, or ``None`` when absent or malformed.
    """
    value = projection.get("recencyActivityEventId")
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value >= 0 else None


def _checked_message_at(
    projection: cabc.Mapping[str, object],
) -> tuple[bool, float | None]:
    """Decode the stored recency check flag and message timestamp.

    For example, an explicit JSON null marks a checked empty history, while a
    malformed value is treated as unchecked so the next sweep re-probes.

    Returns
    -------
    tuple[bool, float | None]
        Whether the check is usable and its finite message timestamp.
    """
    if "recencyCheckedMessageAt" not in projection:
        return False, None
    value = projection["recencyCheckedMessageAt"]
    if value is None:
        return True, None
    if isinstance(value, bool) or not isinstance(value, int | float):
        return False, None
    normalized = float(value)
    return (True, normalized) if math.isfinite(normalized) else (False, None)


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
        has_checked_message_at, checked_message_at = _checked_message_at(projection)
        selected.append(
            EnrichmentProjection(
                session_id=session_id,
                is_removed=projection.get("removed") is True,
                state=raw_state if isinstance(raw_state, str) else None,
                is_archived=bool(projection.get("archived")),
                activity_watermark=projection_activity_watermark(projection) or 0,
                enrichment_fence=projection_enrichment_fence(projection),
                recency_checked=projection.get("recencyChecked") is True,
                recency_activity_event_id=_recency_activity_event_id(projection),
                has_checked_message_at=has_checked_message_at,
                checked_message_at=checked_message_at,
                stored_message_time_null=projection.get("lastMessageAt") is None,
                message_revision=projection_message_revision(projection),
            )
        )
    return selected
