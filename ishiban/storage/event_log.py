"""Incrementally index committed observations in a collector-owned SQLite sidecar.

``collector_log.log_worker`` drives ``LogWriter``, the ``LogIndexer`` of
``ishiban.event_log``. Each batch reads committed journal rows after the
checkpoint, translates them into the domain's terms, folds them through its
``Observation``, words each change with ``ishiban.log_wording`` and commits the
evidence, entries, ``storage.log_search`` documents and checkpoint in one
transaction. An entry without its own repository or configuration shows the
session's, so its search document is rewritten when that label changes. A
failed batch changes nothing. The sidecar is disposable, because the journal
can rebuild it. This module never calls the observer or Lody.

``LogReader`` in ``storage.event_log_reader`` serves the committed index over
its own read-only connection. ``open_log`` binds the two for the ``Store``.
"""

import asyncio
import dataclasses as dc
import typing as typ
import uuid

import msgspec
import sqlalchemy as sa
from sqlalchemy.exc import SQLAlchemyError

from ishiban import diagnostics
from ishiban.event_log import Evidence, LatestTurn, LogIndexError, Observation
from ishiban.log_wording import describe
from ishiban.storage.database import (
    create_engine,
    create_read_only_engine,
    sidecar_database_url,
)
from ishiban.storage.event_log_reader import BATCH, LogReader, read_checkpoint
from ishiban.storage.log_search import WORDS_TABLE, document
from ishiban.storage.models import source_events
from ishiban.storage.serialization import string_field

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

    from ishiban.event_log import Occurrence

# Other journal events carry no session facts that the log reports.
_OCCURRENCES: dict[str, Occurrence] = {
    "snapshot": "state",
    "session.changed": "state",
    "catalogue.changed": "catalogue",
    "turn.started": "turn-started",
    "turn.finished": "turn-finished",
}
# Raise the version when the tables change. An older index is built again.
_VERSION = 1
_LOGGER = diagnostics.get_logger("ishiban.collector_log")
_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS progress (workspace TEXT PRIMARY KEY, cursor INTEGER)",
    """CREATE TABLE IF NOT EXISTS states (
        workspace TEXT, session TEXT, evidence TEXT, repository TEXT, config TEXT,
        PRIMARY KEY(workspace, session))""",
    """CREATE TABLE IF NOT EXISTS entries (
        id INTEGER PRIMARY KEY, workspace TEXT, session TEXT, recorded TEXT,
        kind TEXT, title TEXT, detail TEXT, repository TEXT, config TEXT)""",
    "CREATE INDEX IF NOT EXISTS chronology ON entries(workspace, id)",
    "CREATE INDEX IF NOT EXISTS by_session ON entries(workspace, session)",
    WORDS_TABLE,
)


class _Projection(msgspec.Struct, rename="camel"):
    """Decode only private facts used by the local read model."""

    archived: bool = False
    title: str = ""
    repo_full_name: str | None = None
    latest_turn: dict[str, object] | None = None
    config: str = msgspec.field(name="_agentConfigId", default="")
    message: str = msgspec.field(name="_latestUserMsgId", default="")

    def observation(self, occurrence: Occurrence) -> Observation:
        """Translate a journal row, for example a named finish.

        A turn event always leaves its own turn as the latest one. The payload
        is no substitute, because each source keeps its original evidence.

        Returns
        -------
        Observation
            Evidence independent of the SQLite row shape.
        """
        turn = self.latest_turn or {}
        state = string_field(turn, "state")
        return Observation.of(
            occurrence,
            LatestTurn(
                user_turn_id=string_field(turn, "userTurnId"),
                is_running=state == "running",
                has_failed=state == "failed",
                outcome=state,
                error=string_field(turn, "error"),
            ),
            archived=self.archived,
            message=self.message,
        )


class LogWriter:
    """Own the collector's writes to the sidecar."""

    def __init__(
        self, journal: AsyncEngine, index: AsyncEngine, workspace: str
    ) -> None:
        """Bind the workspace without opening the sidecar or reading history."""
        self._journal = journal
        self._index = index
        self._workspace = workspace
        self._lock = asyncio.Lock()
        self._ready = False
        self._indexed: int | None = None

    @property
    def indexed_through(self) -> int | None:
        """Last committed journal ID, or ``None`` before the first batch."""
        return self._indexed

    async def close(self) -> None:
        """Release the index pool."""
        await self._index.dispose()
        self._ready = False

    async def collect_batch(self) -> bool:
        """Index committed observations even when no API worker is running.

        Returns
        -------
        bool
            Whether another batch is available immediately.

        Raises
        ------
        LogIndexError
            When the journal or sidecar cannot be read or written.
        """
        try:
            async with self._lock, self._index.begin() as db:
                await self._prepare(db)
                cursor, pending = await self._advance(db)
        except (SQLAlchemyError, msgspec.DecodeError, OSError) as error:
            raise LogIndexError(self._indexed) from error
        self._ready = True
        self._indexed = cursor
        return pending

    async def _prepare(self, db: AsyncConnection) -> None:
        """Create the tables once, first dropping those of another version."""
        if self._ready:
            return
        version = (await db.exec_driver_sql("PRAGMA user_version")).scalar()
        if version != _VERSION:
            _LOGGER.info(
                f"operation=event_log.index outcome=rebuilding old_version={version} "
                f"new_version={_VERSION}"
            )
            for table in ("progress", "states", "entries", "words"):
                await db.exec_driver_sql(f"DROP TABLE IF EXISTS {table}")
            self._indexed = None
        for statement in (*_SCHEMA, f"PRAGMA user_version={_VERSION}"):
            await db.exec_driver_sql(statement)

    async def _advance(self, db: AsyncConnection) -> tuple[int, bool]:
        """Commit evidence, search documents and progress together.

        Returns
        -------
        tuple
            The new checkpoint and whether more source rows are waiting.
        """
        cursor = await read_checkpoint(db, self._workspace)
        self._indexed = cursor
        columns = source_events.c
        async with self._journal.connect() as journal:
            rows = (
                await journal.execute(
                    sa
                    .select(
                        columns.id,
                        columns.session_id,
                        columns.event_type,
                        columns.received_at,
                        columns.projection_json,
                    )
                    .where(columns.workspace_id == self._workspace, columns.id > cursor)
                    .order_by(columns.id)
                    .limit(BATCH + 1)
                )
            ).all()
        if not rows:
            return cursor, False
        await self._project(db, rows[:BATCH])
        cursor = rows[min(len(rows), BATCH) - 1].id
        await db.exec_driver_sql(
            "INSERT OR REPLACE INTO progress VALUES (?,?)", (self._workspace, cursor)
        )
        return cursor, len(rows) > BATCH

    async def _project(self, db: AsyncConnection, rows: list[sa.Row]) -> None:
        """Fold journal edges in order and bulk-write only changed sessions."""
        workspace = self._workspace
        previous = await db.execute(
            sa.text(
                "SELECT session, evidence, repository, config FROM states "
                "WHERE workspace=:workspace "
                "AND session IN :sessions"
            ).bindparams(sa.bindparam("sessions", expanding=True)),
            {
                "workspace": workspace,
                "sessions": list({row.session_id for row in rows}),
            },
        )
        rows_before = previous.all()
        states = {
            row.session: msgspec.json.decode(row.evidence, type=Evidence)
            for row in rows_before
        }
        labels = {row.session: (row.repository, row.config) for row in rows_before}
        batch = _Batch(workspace, states)
        self._fold(batch, rows)
        await _relabel(db, workspace, batch.relabelled(labels))
        await batch.save(db)

    def _fold(self, batch: _Batch, rows: list[sa.Row]) -> None:
        """Add every row that describes a session, in journal order.

        Raises
        ------
        LogIndexError
            Naming the journal row whose projection cannot be decoded.
        """
        for row in rows:
            if not (row.session_id and row.projection_json):
                continue
            try:
                batch.add(row)
            except msgspec.DecodeError as error:
                raise LogIndexError(self._indexed, row.id) from error


class _Batch:
    """Collect one transactional set of state and full-text writes."""

    def __init__(self, workspace: str, states: dict[str, Evidence]) -> None:
        """Seed the fold with previously committed session evidence."""
        self.workspace = workspace
        self.states = states
        self.updates: dict[str, tuple] = {}
        self.entries: list[tuple] = []

    def add(self, row: sa.Row) -> None:
        """Fold one event, for example an archive edge after a refresh."""
        session = row.session_id
        occurrence = _OCCURRENCES.get(row.event_type)
        if occurrence is None:
            return
        facts = msgspec.json.decode(row.projection_json, type=_Projection)
        observation = facts.observation(occurrence)
        changes = observation.changes(self.states.get(session))
        self.states[session] = observation.evidence
        repo = facts.repo_full_name or ""
        self.updates[session] = (
            self.workspace,
            session,
            msgspec.json.encode(observation.evidence),
            repo,
            facts.config,
        )
        for ordinal, change in enumerate(changes):
            # Reserve disjoint keys for all six possible facts per journal row.
            self.entries.append((
                row.id * 8 + ordinal,
                self.workspace,
                session,
                row.received_at,
                change.kind,
                facts.title[:512],
                describe(change),
                repo,
                facts.config,
            ))

    def relabelled(
        self, committed: dict[str, tuple[str, str]]
    ) -> dict[str, tuple[str, str]]:
        """Find the sessions whose current labels this batch changes.

        Returns
        -------
        dict
            Session IDs and their new repository and configuration.
        """
        return {
            session: (update[3], update[4])
            for session, update in self.updates.items()
            if session in committed and committed[session] != (update[3], update[4])
        }

    def _documents(self) -> cabc.Iterator[tuple[int, str]]:
        """Prepare each new entry's search document with the labels it shows.

        Yields
        ------
        tuple
            The entry key and its tokens.
        """
        for key, _, session, _, kind, title, detail, repo, config in self.entries:
            update = self.updates[session]
            yield key, _body((kind, title, session, detail, repo, config), update[3:5])

    async def save(self, db: AsyncConnection) -> None:
        """Write the folded changes within the cursor transaction."""
        if self.updates:
            await db.exec_driver_sql(
                "INSERT OR REPLACE INTO states VALUES (?,?,?,?,?)",
                list(self.updates.values()),
            )
        if self.entries:
            await db.exec_driver_sql(
                "INSERT INTO entries VALUES (?,?,?,?,?,?,?,?,?)", self.entries
            )
            await db.exec_driver_sql(
                "INSERT INTO words(rowid,body) VALUES (?,?)", list(self._documents())
            )


def _body(fields: cabc.Sequence[str], inherited: cabc.Sequence[str]) -> str:
    """Join an entry's searchable text, filling labels that it lacks.

    Returns
    -------
    str
        Tokens for the kind, title, session, detail, repository and config.
    """
    *text, repository, config = fields
    return document(
        " ".join((*text, repository or inherited[0], config or inherited[1]))
    )


async def _relabel(
    db: AsyncConnection, workspace: str, changed: dict[str, tuple[str, str]]
) -> None:
    """Rewrite the committed documents that inherit a session's new labels."""
    for session, labels in changed.items():
        result = await db.execute(
            sa.text(
                "SELECT id, kind, title, session, detail, repository, config "
                "FROM entries WHERE workspace=:workspace AND session=:session "
                "AND (repository='' OR config='')"
            ),
            {"workspace": workspace, "session": session},
        )
        documents = [(_body(row[1:], labels), row[0]) for row in result]
        if documents:
            await db.exec_driver_sql("UPDATE words SET body=? WHERE rowid=?", documents)


@dc.dataclass(frozen=True, slots=True)
class SidecarLog:
    """The write and read sides of one workspace's event log."""

    writer: LogWriter
    reader: LogReader

    async def close(self) -> None:
        """Release both pools alongside their journal."""
        await self.writer.close()
        await self.reader.close()


def open_log(journal: AsyncEngine, workspace: str) -> SidecarLog:
    """Bind the sidecar beside a journal, creating and opening nothing.

    Returns
    -------
    SidecarLog
        A writable engine for the collector and a read-only one for the API.
    """
    url = sidecar_database_url(journal.url, ".log.sqlite3")
    if url.database in {None, "", ":memory:"}:
        # Two private databases would never meet, so name one for both sides.
        # Each side keeps its connection open, so the database lasts as long.
        query = {"mode": "memory", "cache": "shared", "uri": "true"}
        url = url.set(database=f"file:event-log-{uuid.uuid4().hex}", query=query)
    return SidecarLog(
        LogWriter(journal, create_engine(url, is_rebuildable=True), workspace),
        LogReader(create_read_only_engine(url), workspace, journal=journal),
    )
