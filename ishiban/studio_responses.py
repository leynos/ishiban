"""Project cache outcomes onto the four Studio HTTP responses."""

import dataclasses as dc
import typing as typ

from ishiban.studio_lody import SyncOutcome

if typ.TYPE_CHECKING:
    from ishiban.storage.remote_cache import SyncWatermark

_FRESH_STATUSES = frozenset({"ok", "not_modified"})


def cached_outcome(
    wm: SyncWatermark | None, now: str, *, force: bool
) -> SyncOutcome | None:
    """Return a cached or backed-off outcome, or None when a refresh is due.

    Returns
    -------
    SyncOutcome or None
        Reusable outcome respecting provider backoff even when forced.
    """
    if wm is None:
        return None
    if wm.retry_after_at and now < wm.retry_after_at:
        return SyncOutcome(
            freshness="stale",
            error_category=wm.last_error_category,
            synced_at=wm.fetched_at,
        )
    if force or wm.last_status not in _FRESH_STATUSES:
        return None
    if now < wm.expires_at:
        return SyncOutcome(freshness="cached", synced_at=wm.fetched_at)
    return None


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


def missing_issue_response(outcome: SyncOutcome | None) -> StudioResponse:
    """Return 503 for a degraded cold issue lookup or 404 when absent.

    Returns
    -------
    StudioResponse
        Empty issue payload paired with HTTP 503 or 404.
    """
    freshness, category = pick_freshness((outcome,))
    return StudioResponse(
        {"freshness": freshness, "errorCategory": category, "issue": None},
        status_code=503 if category is not None else 404,
    )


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
