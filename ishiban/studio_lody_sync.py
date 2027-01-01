"""Bounded Studio Lody sync outcomes and retry metadata."""

import dataclasses as dc
import typing as typ

from ishiban.read_failure import read_failure_category
from ishiban.storage.remote_cache import RemoteCacheStore, SyncWatermark
from ishiban.storage.remote_cache_watermarks import put_failed_watermark

MAX_BACKOFF_SECONDS = 900
PARTIAL_ACCESS = "partial"


@dc.dataclass(frozen=True, slots=True)
class SyncOutcome:
    """Result metadata produced by one bounded Studio sync operation."""

    freshness: typ.Literal["cached", "refreshed", "stale", "revalidated"]
    error_category: str | None = None
    synced_at: str | None = None
    # Owners whose installation inventory failed during an otherwise good sync.
    unverified_owners: frozenset[str] = frozenset()
    is_confirmed_absent: bool = False


@dc.dataclass(frozen=True, slots=True)
class LodySyncTarget:
    """Bind one cache watermark kind to its refresh lifetime."""

    resource_kind: str
    ttl_seconds: int


async def stale_lody_outcome(
    store: RemoteCacheStore,
    workspace_id: str,
    target: LodySyncTarget,
    error: BaseException,
) -> SyncOutcome:
    """Record one redacted Lody failure and return a stale cache outcome.

    Returns
    -------
    SyncOutcome
        Stale outcome carrying only the fixed failure category.
    """
    category = read_failure_category(error)
    await record_sync_failure(
        store, target.resource_kind, workspace_id, (category, None)
    )
    return SyncOutcome(freshness="stale", error_category=category)


async def refreshed_lody_outcome(
    store: RemoteCacheStore,
    workspace_id: str,
    target: LodySyncTarget,
    fetched_at: str,
) -> SyncOutcome:
    """Record a successful cache replacement using its observation timestamp.

    Returns
    -------
    SyncOutcome
        Refreshed outcome after the matching watermark is written.
    """
    await store.write_watermark(
        SyncWatermark(
            resource_kind=target.resource_kind,
            scope_key=workspace_id,
            fetched_at=fetched_at,
            expires_at=store.clock.after_iso(target.ttl_seconds),
            last_status="ok",
        )
    )
    return SyncOutcome(freshness="refreshed")


def backoff_seconds(failures: int, retry_after: int | None) -> int:
    """Choose the wait before the next upstream read of a failed resource.

    Returns
    -------
    int
        The provider's positive delay, or 30 seconds doubled for each earlier
        failure up to ``MAX_BACKOFF_SECONDS``.
    """
    if retry_after is not None and retry_after > 0:
        return retry_after
    return min(MAX_BACKOFF_SECONDS, 30 * 2 ** min(10, failures - 1))


async def record_sync_failure(
    store: RemoteCacheStore,
    resource_kind: str,
    scope_key: str,
    failure: tuple[str, int | None],
) -> None:
    """Persist exponential backoff metadata after one failed upstream sync.

    ``PARTIAL_ACCESS`` is a status of its own, with no provider error to store.
    """
    category, retry_after_seconds = failure
    is_partial = category == PARTIAL_ACCESS
    previous = await store.read_watermark(resource_kind, scope_key)
    failures = 1 if previous is None else previous.consecutive_failures + 1
    delay = backoff_seconds(failures, retry_after_seconds)
    now = store.clock.now_iso()
    await put_failed_watermark(
        store,
        SyncWatermark(
            resource_kind=resource_kind,
            scope_key=scope_key,
            fetched_at=previous.fetched_at if previous else now,
            expires_at=now,
            last_status="partial" if is_partial else "error",
            etag=None if previous is None else previous.etag,
            last_error_category=None if is_partial else category,
            consecutive_failures=failures,
            retry_after_at=store.clock.after_iso(delay),
        ),
    )
