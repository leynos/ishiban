"""Incrementally index committed observations in a collector-owned SQLite sidecar."""

import asyncio
import typing as typ

import msgspec
import sqlalchemy as sa
from sqlalchemy.exc import OperationalError

from ishiban.event_log import Evidence, LogEntry, LogUnavailableError, Observation
from ishiban.storage.database import create_engine, sidecar_database_url
from ishiban.storage.log_search import document, expression
from ishiban.storage.models import source_events
from ishiban.storage.serialization import decode_object, string_field

if typ.TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

    from ishiban.event_log import LogPage, LogQuery

_BATCH = 256
_PAGE = 80
_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS progress (workspace TEXT PRIMARY KEY, cursor INTEGER)",
    """CREATE TABLE IF NOT EXISTS states (
        workspace TEXT, session TEXT, evidence TEXT, repository TEXT, config TEXT,
        PRIMARY KEY(workspace, session))""",
    """CREATE TABLE IF NOT EXISTS entries (
        id INTEGER PRIMARY KEY, workspace TEXT, session TEXT, recorded TEXT,
        kind TEXT, title TEXT, detail TEXT, repository TEXT, config TEXT)""",
    "CREATE INDEX IF NOT EXISTS chronology ON entries(workspace, id)",
    "CREATE VIRTUAL TABLE IF NOT EXISTS words USING fts5(body)",
)
_SELECT = """
    SELECT e.id, e.session AS sessionId, e.recorded, e.kind, e.title, e.detail,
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


class _Projection(msgspec.Struct, rename="camel"):
    """Decode only private facts used by the local read model."""

    archived: bool = False
    title: str = ""
    repo_full_name: str | None = None
    latest_turn: dict[str, object] | None = None
    config: str = msgspec.field(name="_agentConfigId", default="")
    message: str = msgspec.field(name="_latestUserMsgId", default="")

    def observation(self, event: str, payload: str) -> Observation:
        """Translate a journal row, for example a named finish.

        Returns
        -------
        Observation
            Evidence independent of the SQLite row shape.
        """
        turn = self.latest_turn or {}
        active = string_field(turn, "state") == "running"
        evidence = Evidence(
            self.archived,
            self.message,
            string_field(turn, "userTurnId") if active else "",
        )
        data = decode_object(payload) if event.startswith("turn.") else {}
        return Observation(
            event,
            evidence,
            string_field(data, "userTurnId")[:256],
            string_field(data, "outcome"),
            string_field(data, "error")[:4096],
        )


class LogMirror:
    """Keep collector writes and API queries on independent transactions."""

    def __init__(self, journal: AsyncEngine, workspace: str) -> None:
        """Bind the workspace without opening the sidecar or reading history."""
        self._journal = journal
        self._workspace = workspace
        self._index = create_engine(sidecar_database_url(journal.url, ".log.sqlite3"))
        self._lock = asyncio.Lock()
        self._ready = False

    async def close(self) -> None:
        """Release the optional index pool alongside its journal."""
        await self._index.dispose()
        self._ready = False

    async def collect_batch(self) -> bool:
        """Index committed observations even when no API worker is running.

        Returns
        -------
        bool
            Whether another batch is available immediately.
        """
        async with self._lock, self._index.begin() as db:
            if not self._ready:
                for statement in _SCHEMA:
                    await db.exec_driver_sql(statement)
            pending = await self._advance(db)
        self._ready = True
        return pending

    async def page(self, query: LogQuery) -> LogPage:
        """Read a bounded page, for example before entry 100.

        Returns
        -------
        LogPage
            A workspace-bound frame with an exclusive continuation.

        Raises
        ------
        LogUnavailableError
            When the collector has not published a readable sidecar.
        """
        try:
            async with self._index.connect() as db:
                return await self._read(db, query)
        except OperationalError as error:
            raise LogUnavailableError from error

    async def _read(self, db: AsyncConnection, query: LogQuery) -> LogPage:
        """Read labels and events from the same committed snapshot.

        Returns
        -------
        LogPage
            The requested page with suggestions on the first read.
        """
        frame: LogPage = {
            "workspaceId": self._workspace,
            "indexedThrough": await self._cursor(db),
            "entries": [],
            "next": None,
        }
        rows = (
            (
                await db.execute(
                    _SEARCH if query.search else _READ,
                    {
                        "workspace": self._workspace,
                        "before": query.before or 2**63 - 1,
                        "repository": query.repository,
                        "config": query.config,
                        "terms": expression(query.search),
                        "count": _PAGE + 1,
                    },
                )
            )
            .mappings()
            .all()
        )
        if query.before is None:
            choices = await db.execute(
                sa.text(
                    "SELECT DISTINCT repository,config FROM states "
                    "WHERE workspace=:workspace ORDER BY repository,config "
                    "LIMIT 2000"
                ),
                {"workspace": self._workspace},
            )
            pairs = choices.all()
            frame["repositories"] = sorted({r for r, _ in pairs if r})
            frame["configs"] = sorted({c for _, c in pairs if c})
        frame["entries"] = [
            msgspec.convert(dict(row), type=LogEntry) for row in rows[:_PAGE]
        ]
        if len(rows) > _PAGE:
            frame["next"] = rows[_PAGE - 1]["id"]
        return frame

    async def _cursor(self, db: AsyncConnection) -> int:
        """Read the checkpoint within the page or writer transaction.

        Returns
        -------
        int
            Last committed journal ID or zero for a new workspace.
        """
        return (
            await db.scalar(
                sa.text("SELECT cursor FROM progress WHERE workspace=:workspace"),
                {"workspace": self._workspace},
            )
            or 0
        )

    async def _advance(self, db: AsyncConnection) -> bool:
        """Commit evidence, search documents and progress together.

        Returns
        -------
        bool
            Whether more source rows are waiting.
        """
        cursor = await self._cursor(db)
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
                        columns.payload_json,
                    )
                    .where(columns.workspace_id == self._workspace, columns.id > cursor)
                    .order_by(columns.id)
                    .limit(_BATCH + 1)
                )
            ).all()
        if not rows:
            return False
        await self._project(db, rows[:_BATCH])
        cursor = rows[min(len(rows), _BATCH) - 1].id
        await db.exec_driver_sql(
            "INSERT OR REPLACE INTO progress VALUES (?,?)", (self._workspace, cursor)
        )
        return len(rows) > _BATCH

    async def _project(self, db: AsyncConnection, rows: list[sa.Row]) -> None:
        """Fold journal edges in order and bulk-write only changed sessions."""
        workspace = self._workspace
        previous = await db.execute(
            sa.text(
                "SELECT session, evidence FROM states WHERE workspace=:workspace "
                "AND session IN :sessions"
            ).bindparams(sa.bindparam("sessions", expanding=True)),
            {
                "workspace": workspace,
                "sessions": list({row.session_id for row in rows}),
            },
        )
        states = {
            key: msgspec.json.decode(value, type=Evidence) for key, value in previous
        }
        batch = _Batch(workspace, states)
        for row in rows:
            if row.session_id and row.projection_json:
                batch.add(row)
        await batch.save(db)


class _Batch:
    """Collect one transactional set of state and full-text writes."""

    def __init__(self, workspace: str, states: dict[str, Evidence]) -> None:
        """Seed the fold with previously committed session evidence."""
        self.workspace = workspace
        self.states = states
        self.updates: dict[str, tuple] = {}
        self.entries: list[tuple] = []
        self.words: list[tuple[int, str]] = []

    def add(self, row: sa.Row) -> None:
        """Fold one event, for example an archive edge after a refresh."""
        session = row.session_id
        if row.event_type not in {
            "snapshot",
            "session.changed",
            "catalogue.changed",
            "turn.started",
            "turn.finished",
        }:
            return
        facts = msgspec.json.decode(row.projection_json, type=_Projection)
        observation = facts.observation(row.event_type, row.payload_json)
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
        for ordinal, (kind, detail) in enumerate(changes):
            # Reserve disjoint keys for all six possible facts per journal row.
            key = row.id * 8 + ordinal
            title = facts.title[:512]
            self.entries.append((
                key,
                self.workspace,
                session,
                row.received_at,
                kind,
                title,
                detail,
                repo,
                facts.config,
            ))
            self.words.append((
                key,
                document(" ".join((kind, title, session, detail, repo, facts.config))),
            ))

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
                "INSERT INTO words(rowid,body) VALUES (?,?)", self.words
            )
