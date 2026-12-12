"""Bounded Studio Lody sync outcomes and retry metadata."""

import dataclasses as dc
import datetime as dt
import typing as typ

import msgspec

from ishiban.protocol import ProtocolError
from ishiban.storage.remote_cache import RemoteCacheStore, SyncWatermark, utc_now_iso

MAX_BACKOFF_SECONDS = 900


@dc.dataclass(frozen=True, slots=True)
class SyncOutcome:
    """Result metadata produced by one bounded Studio sync operation."""

    freshness: typ.Literal["cached", "refreshed", "stale", "revalidated"]
    error_category: str | None = None
    synced_at: str | None = None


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
    category = _lody_error_category(error)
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
            expires_at=future_utc_iso(target.ttl_seconds),
            last_status="ok",
        )
    )
    return SyncOutcome(freshness="refreshed")


def future_utc_iso(seconds: int) -> str:
    """Return an ISO-8601 UTC timestamp ``seconds`` from now.

    Returns
    -------
    str
        UTC timestamp string with trailing ``Z``.
    """
    target = dt.datetime.now(dt.UTC) + dt.timedelta(seconds=seconds)
    return target.isoformat().replace("+00:00", "Z")


def _lody_error_category(error: BaseException) -> str:
    """Map one Lody CLI failure to its fixed ADR 0011 diagnostic category.

    Returns
    -------
    str
        One of ``deadline``, ``protocol``, or ``cli``.
    """
    match error:
        case TimeoutError():
            return "deadline"
        case ProtocolError() | msgspec.DecodeError():
            return "protocol"
        case _:
            return "cli"


async def record_sync_failure(
    store: RemoteCacheStore,
    resource_kind: str,
    scope_key: str,
    failure: tuple[str, int | None],
) -> None:
    """Persist exponential backoff metadata after one failed upstream sync."""
    category, retry_after_seconds = failure
    previous = await store.read_watermark(resource_kind, scope_key)
    failures = 1 if previous is None else previous.consecutive_failures + 1
    delay = (
        retry_after_seconds
        if retry_after_seconds is not None and retry_after_seconds > 0
        else min(MAX_BACKOFF_SECONDS, 30 * (2 ** min(10, failures - 1)))
    )
    now = utc_now_iso()
    await store.write_watermark(
        SyncWatermark(
            resource_kind=resource_kind,
            scope_key=scope_key,
            fetched_at=previous.fetched_at if previous else now,
            expires_at=now,
            last_status="error",
            etag=None if previous is None else previous.etag,
            last_error_category=category,
            consecutive_failures=failures,
            retry_after_at=future_utc_iso(delay),
        )
    )
