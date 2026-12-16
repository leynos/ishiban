"""Disposable XDG SQLite cache engine, corruption recovery, and watermarks.

For example, ``RemoteCacheStore(cache_dir)`` initializes
``$XDG_CACHE_HOME/ishiban/remote-cache.sqlite3`` with WAL mode, strict foreign
keys, automatic corruption recovery, ``github_app_id`` binding, and bounded
LRU issue eviction while leaving ``$XDG_STATE_HOME/ishiban`` untouched.
"""

import dataclasses as dc
import logging
import sqlite3
import typing as typ

import sqlalchemy as sa
from sqlalchemy.engine import URL
from sqlalchemy.exc import DatabaseError

from ishiban.storage.database import create_engine
from ishiban.storage.remote_cache_clock import utc_now_iso as utc_now_iso
from ishiban.storage.remote_cache_schema import REMOTE_CACHE_DDL, SCHEMA_VERSION

if typ.TYPE_CHECKING:
    import pathlib

    from sqlalchemy.ext.asyncio import AsyncEngine

LOGGER = logging.getLogger(__name__)

REMOTE_CACHE_FILENAME = "remote-cache.sqlite3"
DEFAULT_GITHUB_HOST = "github.com"
MAX_CACHED_ISSUES = 5_000
MAX_COMMENTS_PER_ISSUE = 50
MAX_MARKDOWN_BYTES = 262_144


def truncate_utf8_bytes(
    text: str, *, max_bytes: int = MAX_MARKDOWN_BYTES
) -> tuple[str, bool]:
    """Truncate ``text`` cleanly on a UTF-8 code-point boundary.

    Returns
    -------
    tuple[str, bool]
        Truncated text and whether truncation occurred.

    Examples
    --------
    >>> truncate_utf8_bytes("hello", max_bytes=10)
    ('hello', False)
    """
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text, False
    clipped = encoded[:max_bytes].decode("utf-8", errors="ignore")
    return clipped, True


@dc.dataclass(frozen=True, slots=True)
class SyncWatermark:
    """Persisted revalidation and exponential-backoff state for one cache scope."""

    resource_kind: str
    scope_key: str
    fetched_at: str
    expires_at: str
    last_status: str
    etag: str | None = None
    last_error_category: str | None = None
    consecutive_failures: int = 0
    retry_after_at: str | None = None


def _database_url(db_path: pathlib.Path) -> URL:
    """Build an async SQLite URL targeting ``db_path``.

    Returns
    -------
    sqlalchemy.engine.URL
        Async ``sqlite+aiosqlite`` URL.
    """
    return URL.create("sqlite+aiosqlite", database=str(db_path))


def _remove_database_files(db_path: pathlib.Path) -> None:
    """Remove a corrupted or outdated cache database and its WAL/SHM siblings."""
    for suffix in ("", "-wal", "-shm"):
        candidate = db_path.parent / f"{db_path.name}{suffix}"
        if candidate.exists():
            candidate.unlink()


class _SchemaMismatch(sqlite3.DatabaseError):
    """A disposable schema version cannot be reused."""


class RemoteCacheStore:
    """Manage ``remote-cache.sqlite3`` lifecycle, metadata, watermarks, and LRU.

    Examples
    --------
    Call ``await store.initialize()`` before queries and ``await store.close()``
    during server shutdown.
    """

    def __init__(
        self,
        cache_directory: pathlib.Path,
        *,
        max_cached_issues: int = MAX_CACHED_ISSUES,
    ) -> None:
        """Prepare an unopened remote-cache handle inside ``cache_directory``."""
        self.cache_directory = cache_directory
        self.db_path = cache_directory / REMOTE_CACHE_FILENAME
        self.max_cached_issues = max_cached_issues
        self._engine: AsyncEngine | None = None

    @property
    def engine(self) -> AsyncEngine:
        """The active async SQLite engine once initialized.

        Returns
        -------
        sqlalchemy.ext.asyncio.AsyncEngine
            Initialized SQLite WAL engine.

        Raises
        ------
        RuntimeError
            If :meth:`initialize` has not been called yet.
        """
        if self._engine is None:
            message = "RemoteCacheStore has not been initialized."
            raise RuntimeError(message)
        return self._engine

    async def initialize(self) -> None:
        """Create ``remote-cache.sqlite3`` with ``0o700`` parent mode and schema.

        Corrupt SQLite headers or mismatched ``schema_version`` values trigger
        safe disposal, removal of the disposable cache files, recreation, and
        one redacted ``Remote cache reset category=storage`` warning.

        Raises
        ------
        DatabaseError
            Propagate transient failures without removing the database.
        """
        self.cache_directory.mkdir(parents=True, exist_ok=True)
        self.cache_directory.chmod(0o700)
        try:
            await self._open_and_apply_schema()
        except (DatabaseError, sqlite3.DatabaseError) as error:
            original = error.orig if isinstance(error, DatabaseError) else error
            code = getattr(original, "sqlite_errorcode", None)
            if not isinstance(original, _SchemaMismatch) and code not in {
                sqlite3.SQLITE_CORRUPT,
                sqlite3.SQLITE_NOTADB,
            }:
                await self.close()
                raise
            await self._reset_corrupt_cache()

    async def _open_and_apply_schema(self) -> None:
        """Open the engine, verify ``schema_version``, and apply STRICT DDL.

        Raises
        ------
        _SchemaMismatch
            When the cache schema version has changed.
        """
        self._engine = create_engine(_database_url(self.db_path))
        async with self._engine.begin() as conn:
            for statement in REMOTE_CACHE_DDL:
                await conn.execute(sa.text(statement))
            current = await conn.scalar(
                sa.text("SELECT value FROM cache_meta WHERE key = 'schema_version'")
            )
            if current is not None and current != str(SCHEMA_VERSION):
                message = "Outdated remote cache schema version."
                raise _SchemaMismatch(message)
            if current is None:
                await conn.execute(
                    sa.text(
                        "INSERT INTO cache_meta (key, value, updated_at) "
                        "VALUES ('schema_version', :ver, :now)"
                    ),
                    {"ver": str(SCHEMA_VERSION), "now": utc_now_iso()},
                )

    async def _reset_corrupt_cache(self) -> None:
        """Dispose, unlink, and recreate a corrupted or stale cache database."""
        await self.close()
        _remove_database_files(self.db_path)
        LOGGER.warning("Remote cache reset category=storage")
        await self._open_and_apply_schema()

    async def close(self) -> None:
        """Dispose the SQLite connection pool cleanly."""
        if self._engine is not None:
            await self._engine.dispose()
            self._engine = None

    async def meta_value(self, key: str) -> str | None:
        """Return one value from ``cache_meta`` or ``None`` when absent.

        Returns
        -------
        str or None
            Stored metadata string or ``None``.
        """
        async with self.engine.connect() as conn:
            result = await conn.scalar(
                sa.text("SELECT value FROM cache_meta WHERE key = :key"),
                {"key": key},
            )
            return None if result is None else str(result)

    async def ensure_github_app_id(
        self, app_id: int, *, github_host: str = DEFAULT_GITHUB_HOST
    ) -> bool:
        """Bind ``cache_meta.github_app_id`` and purge private rows on change.

        Returns
        -------
        bool
            ``True`` when an existing different ``github_app_id`` triggered a
            private-repository cache purge.
        """
        now = utc_now_iso()
        async with self.engine.begin() as conn:
            current = await conn.scalar(
                sa.text("SELECT value FROM cache_meta WHERE key = 'github_app_id'")
            )
            purged = False
            if current is not None and current != str(app_id):
                await conn.execute(
                    sa.text(
                        "DELETE FROM github_issues WHERE github_host = :host "
                        "AND repository IN ("
                        "  SELECT repository FROM github_repositories "
                        "  WHERE github_host = :host AND is_private = 1"
                        ")"
                    ),
                    {"host": github_host},
                )
                await conn.execute(
                    sa.text(
                        "UPDATE github_repositories "
                        "SET installation_id = NULL, access_status = 'not_installed' "
                        "WHERE github_host = :host"
                    ),
                    {"host": github_host},
                )
                for statement in (
                    "DELETE FROM roadmap_exports WHERE github_host = :host",
                    "DELETE FROM github_app_installations WHERE github_host = :host",
                ):
                    await conn.execute(sa.text(statement), {"host": github_host})
                await conn.execute(
                    sa.text(
                        "DELETE FROM sync_watermarks WHERE resource_kind LIKE 'github%'"
                    )
                )
                purged = True
            await conn.execute(
                sa.text(
                    "INSERT INTO cache_meta (key, value, updated_at) "
                    "VALUES ('github_app_id', :val, :now) "
                    "ON CONFLICT(key) DO UPDATE SET "
                    "value = excluded.value, updated_at = excluded.updated_at"
                ),
                {"val": str(app_id), "now": now},
            )
            return purged

    async def read_watermark(
        self, resource_kind: str, scope_key: str
    ) -> SyncWatermark | None:
        """Load one ``sync_watermarks`` row if present.

        Returns
        -------
        SyncWatermark or None
            Stored watermark or ``None``.
        """
        async with self.engine.connect() as conn:
            row = (
                (
                    await conn.execute(
                        sa.text(
                            "SELECT resource_kind, scope_key, fetched_at, expires_at, "
                            "last_status, etag, last_error_category, "
                            "consecutive_failures, retry_after_at "
                            "FROM sync_watermarks "
                            "WHERE resource_kind = :kind AND scope_key = :scope"
                        ),
                        {"kind": resource_kind, "scope": scope_key},
                    )
                )
                .mappings()
                .first()
            )
        if row is None:
            return None
        return SyncWatermark(
            resource_kind=str(row["resource_kind"]),
            scope_key=str(row["scope_key"]),
            fetched_at=str(row["fetched_at"]),
            expires_at=str(row["expires_at"]),
            last_status=str(row["last_status"]),
            etag=None if row["etag"] is None else str(row["etag"]),
            last_error_category=(
                None
                if row["last_error_category"] is None
                else str(row["last_error_category"])
            ),
            consecutive_failures=int(row["consecutive_failures"]),
            retry_after_at=(
                None if row["retry_after_at"] is None else str(row["retry_after_at"])
            ),
        )

    async def write_watermark(self, watermark: SyncWatermark) -> None:
        """Insert or replace one ``sync_watermarks`` record atomically."""
        async with self.engine.begin() as conn:
            await conn.execute(
                sa.text(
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
                ),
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

    async def prune_lru_issues(self) -> int:
        """Evict oldest ``last_accessed_at`` issues beyond ``max_cached_issues``.

        Returns
        -------
        int
            Number of evicted issue rows.
        """
        async with self.engine.begin() as conn:
            result = await conn.execute(
                sa.text(
                    "DELETE FROM github_issues "
                    "WHERE rowid IN ("
                    "  SELECT rowid FROM github_issues "
                    "  ORDER BY last_accessed_at DESC, rowid DESC "
                    "  LIMIT -1 OFFSET :cap"
                    ")"
                ),
                {"cap": self.max_cached_issues},
            )
            return int(result.rowcount or 0)

    async def count_orphan_comments(self) -> int:
        """Return the number of ``github_issue_comments`` lacking a parent issue.

        Returns
        -------
        int
            Orphan count (always ``0`` under foreign-key cascade enforcement).
        """
        async with self.engine.connect() as conn:
            count = await conn.scalar(
                sa.text(
                    "SELECT count(*) FROM github_issue_comments c "
                    "WHERE NOT EXISTS ("
                    "  SELECT 1 FROM github_issues i "
                    "  WHERE i.github_host = c.github_host "
                    "    AND i.repository = c.repository "
                    "    AND i.issue_number = c.issue_number"
                    ")"
                )
            )
            return int(count or 0)
