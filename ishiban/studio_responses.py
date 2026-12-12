"""Project cache outcomes onto the four Studio HTTP responses."""

import dataclasses as dc
import typing as typ

if typ.TYPE_CHECKING:
    from ishiban.studio_lody import SyncOutcome


@dc.dataclass(frozen=True, slots=True)
class StudioResponse:
    """Read-only Studio JSON payload paired with its HTTP status code."""

    payload: dict[str, object]
    status_code: int = 200


def pick_freshness(
    outcomes: tuple[SyncOutcome | None, ...],
) -> tuple[str, str | None]:
    """Combine sync outcomes into one freshness label and optional error code.

    Returns
    -------
    tuple[str, str | None]
        Freshness label and first redacted error category when degraded.
    """
    first_freshness = "cached"
    for item in outcomes:
        if item is None:
            continue
        if item.error_category is not None:
            return "stale", item.error_category
        if first_freshness == "cached" and item.freshness != "cached":
            first_freshness = item.freshness
    return first_freshness, None


def studio_response(
    fields: dict[str, object],
    outcomes: tuple[SyncOutcome | None, ...],
    *,
    is_empty: bool,
) -> StudioResponse:
    """Build one :class:`StudioResponse` with freshness and 503 cold fallback.

    Returns
    -------
    StudioResponse
        JSON payload paired with HTTP 200 (warm/fresh) or 503 (cold error).
    """
    freshness, category = pick_freshness(outcomes)
    return StudioResponse(
        payload={
            "freshness": freshness,
            "errorCategory": category,
            "syncedAt": min(
                (item.synced_at for item in outcomes if item and item.synced_at),
                default=None,
            ),
            **fields,
        },
        status_code=503 if is_empty and category is not None else 200,
    )
