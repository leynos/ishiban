"""Write sync watermarks in the same transaction as the rows they describe.

A watermark holds the ETag that lets GitHub answer 304. One that outlives its
rows, for example after a purge, would make each later read an empty success.
"""

import typing as typ

import sqlalchemy as sa

if typ.TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncConnection

    from ishiban.storage.remote_cache import RemoteCacheStore, SyncWatermark

_PUT = sa.text(
    "INSERT INTO sync_watermarks ("
    "resource_kind, scope_key, etag, fetched_at, expires_at, "
    "last_status, last_error_category, consecutive_failures, "
    "retry_after_at"
    ") VALUES ("
    ":kind, :scope, :etag, :fetched, :expires, :status, "
    ":err_cat, :failures, :retry_after"
    ") ON CONFLICT(resource_kind, scope_key) DO UPDATE SET "
    "etag = excluded.etag, fetched_at = excluded.fetched_at, "
    "expires_at = excluded.expires_at, "
    "last_status = excluded.last_status, "
    "last_error_category = excluded.last_error_category, "
    "consecutive_failures = excluded.consecutive_failures, "
    "retry_after_at = excluded.retry_after_at"
)
_FIND = sa.text(
    "SELECT 1 FROM sync_watermarks "
    "WHERE resource_kind = :kind AND scope_key = :scope AND etag IS :etag"
)


async def put_watermark(conn: AsyncConnection, watermark: SyncWatermark) -> None:
    """Insert or replace one watermark in the caller's transaction."""
    await conn.execute(
        _PUT,
        {
            "kind": watermark.resource_kind,
            "scope": watermark.scope_key,
            "etag": watermark.etag,
            "fetched": watermark.fetched_at,
            "expires": watermark.expires_at,
            "status": watermark.last_status,
            "err_cat": watermark.last_error_category,
            "failures": watermark.consecutive_failures,
            "retry_after": watermark.retry_after_at,
        },
    )


async def renew_watermark(store: RemoteCacheStore, watermark: SyncWatermark) -> bool:
    """Extend a watermark after a 304, unless its ETag has gone.

    For example, a purge may delete the rows and their ETag while GitHub
    answers. That 304 then describes nothing in the cache.

    Returns
    -------
    bool
        ``False``, with nothing written, when the caller must read in full.
    """
    async with store.engine.begin() as conn:
        found = await conn.scalar(
            _FIND,
            {
                "kind": watermark.resource_kind,
                "scope": watermark.scope_key,
                "etag": watermark.etag,
            },
        )
        if found is None:
            return False
        await put_watermark(conn, watermark)
    return True
