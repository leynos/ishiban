"""Serve pages of the event log from its committed sidecar, without writing.

``LogReader`` is the ``EventLog`` port of ``ishiban.event_log`` for
``event_log_api``. Its engine is read-only, so a request never creates or
changes the sidecar that ``storage.event_log`` writes. Until the collector has
committed one, or while it is corrupt, reads raise ``LogUnavailableError``. The
page, its filter choices and the checkpoint come from one transaction.
"""

import sqlite3
import typing as typ

import msgspec
import sqlalchemy as sa
from sqlalchemy.exc import DatabaseError, OperationalError

from ishiban.event_log import LogEntry, LogPage, LogUnavailableError
from ishiban.storage.log_search import expression
from ishiban.storage.models import source_events

if typ.TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

    from ishiban.event_log import LogQuery

PAGE_SIZE = 80
# Journal rows in one index transaction.
BATCH = 1024
_SELECT = """
    SELECT e.id, e.session AS session_id, e.recorded, e.kind, e.title, e.detail,
           coalesce(nullif(e.repository,''), s.repository) AS repository,
           coalesce(nullif(e.config,''), s.config) AS config
    FROM entries e JOIN states s USING(workspace, session)
"""
_WHERE = """
    e.workspace=:workspace AND e.id < :before
      AND (:repository='' OR
           coalesce(nullif(e.repository,''), s.repository)=:repository)
      AND (:config='' OR coalesce(nullif(e.config,''), s.config)=:config)
    ORDER BY e.id DESC LIMIT :count
"""
_READ = sa.text(_SELECT + " WHERE " + _WHERE)
_SEARCH = sa.text(
    _SELECT + " JOIN words ON e.id=words.rowid WHERE words MATCH :terms AND " + _WHERE
)


async def read_checkpoint(db: AsyncConnection, workspace: str) -> int:
    """Read the checkpoint within the caller's page or writer transaction.

    Returns
    -------
    int
        Last committed journal ID or zero for a new workspace.
    """
    return (
        await db.scalar(
            sa.text("SELECT cursor FROM progress WHERE workspace=:workspace"),
            {"workspace": workspace},
        )
        or 0
    )


def _is_unreadable(error: DatabaseError) -> bool:
    """Tell a missing, busy or damaged index from a fault in the query.

    Returns
    -------
    bool
        Whether the sidecar itself cannot be read.
    """
    code = getattr(error.orig, "sqlite_errorcode", 0) & 0xFF
    damaged = code in {sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB}
    return damaged or isinstance(error, OperationalError)


class LogReader:
    """Read one workspace's committed index."""

    def __init__(
        self,
        index: AsyncEngine,
        workspace: str,
        *,
        journal: AsyncEngine,
        page_size: int = PAGE_SIZE,
    ) -> None:
        """Bind a read-only engine without opening the sidecar.

        The journal only shows how far behind the index is. Its owner closes it.
        """
        self._journal = journal
        self._index = index
        self._workspace = workspace
        self._page_size = page_size

    async def close(self) -> None:
        """Release the index pool."""
        await self._index.dispose()

    async def page(self, query: LogQuery) -> LogPage:
        """Read a bounded page, for example before entry 100.

        Returns
        -------
        LogPage
            A workspace-bound page with an exclusive continuation.

        Raises
        ------
        LogUnavailableError
            When the collector has not published a readable sidecar.
        DatabaseError
            For any other database fault, which is a server error.
        """
        try:
            async with self._index.connect() as db:
                return await self._read(db, query)
        except DatabaseError as error:
            if not _is_unreadable(error):
                raise
            raise LogUnavailableError from error

    async def _read(self, db: AsyncConnection, query: LogQuery) -> LogPage:
        """Read labels and events from the same committed snapshot.

        Returns
        -------
        LogPage
            The requested page with suggestions on the first read.
        """
        indexed_through = await read_checkpoint(db, self._workspace)
        result = await db.execute(
            _SEARCH if query.search else _READ,
            {
                "workspace": self._workspace,
                "before": query.before or 2**63 - 1,
                "repository": query.repository,
                "config": query.config,
                "terms": expression(query.search),
                "count": self._page_size + 1,
            },
        )
        rows = result.mappings().all()
        repositories, configs = (
            await self._choices(db) if query.before is None else (None, None)
        )
        entries = tuple(
            msgspec.convert(dict(row), type=LogEntry) for row in rows[: self._page_size]
        )
        return LogPage(
            workspace_id=self._workspace,
            indexed_through=indexed_through,
            is_indexing=await self._is_behind(indexed_through),
            entries=entries,
            next_before=entries[-1].id if len(rows) > self._page_size else None,
            repositories=repositories,
            configs=configs,
        )

    async def _is_behind(self, indexed_through: int) -> bool:
        """Check for a backfill, whether or not a collector is running.

        Returns
        -------
        bool
            False for the few rows that a current index has yet to read.
        """
        columns = source_events.c
        waiting = (
            sa
            .select(columns.id)
            .where(
                columns.workspace_id == self._workspace, columns.id > indexed_through
            )
            .order_by(columns.id)
            .limit(1)
            .offset(BATCH if indexed_through else 0)
        )
        async with self._journal.connect() as db:
            return await db.scalar(waiting) is not None

    async def _choices(
        self, db: AsyncConnection
    ) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """List the known repositories and agent configurations to filter by.

        Returns
        -------
        tuple
            Sorted repository names and configuration identifiers.
        """
        result = await db.execute(
            sa.text(
                "SELECT DISTINCT repository,config FROM states "
                "WHERE workspace=:workspace ORDER BY repository,config LIMIT 2000"
            ),
            {"workspace": self._workspace},
        )
        pairs = result.all()
        return (
            tuple(sorted({r for r, _ in pairs if r})),
            tuple(sorted({c for _, c in pairs if c})),
        )
