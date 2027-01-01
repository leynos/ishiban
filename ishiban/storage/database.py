"""SQLite connection configuration, Alembic schema initialization and sidecars.

For example, Store migrates the journal here. SidecarDatabase shares URL
derivation, table creation and bounded lock retries across sidecars.
"""

import asyncio
import contextlib
import sqlite3
import typing as typ
from pathlib import Path

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy import event as sa_event
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.util import asbool

from ishiban import diagnostics

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

EXPECTED_SCHEMA_HEAD = "0007_settled_sessions"
SIDECAR_INITIALIZE_ATTEMPTS = 5
_MAX_DIAGNOSTIC_COUNT = 2_147_483_647
type SidecarInitializeOperation = typ.Literal[
    "ensure_sidecar_table", "upgrade_annotations"
]
type SidecarRetryOutcome = typ.Literal["retry", "exhausted"]
_LOGGER = diagnostics.get_logger(__name__)


class SidecarRetryDiagnostics:
    """Own saturating fixed-label counters for sidecar initialization retries."""

    def __init__(self) -> None:
        """Start one sidecar retry diagnostics recorder at zero."""
        self._counts: dict[str, int] = {
            f"sidecar_retry.{operation}.{outcome}": 0
            for operation in ("ensure_sidecar_table", "upgrade_annotations")
            for outcome in ("retry", "exhausted")
        }

    def record(
        self, operation: SidecarInitializeOperation, outcome: SidecarRetryOutcome
    ) -> None:
        """Saturate one fixed-label sidecar initialization counter."""
        key = f"sidecar_retry.{operation}.{outcome}"
        self._counts[key] = min(_MAX_DIAGNOSTIC_COUNT, self._counts[key] + 1)

    def snapshot(self) -> dict[str, int]:
        """Return a fixed-label snapshot of sidecar initialization retries.

        Returns
        -------
        dict of str to int
            Saturating counts keyed by operation and retry outcome.
        """
        return dict(self._counts)


def create_engine(
    database_url: str | URL, *, is_read_only: bool = False, is_rebuildable: bool = False
) -> AsyncEngine:
    """Create an async SQLite engine with explicit transaction semantics.

    Accepting a URL object as well as a string keeps a decoded database path
    intact, so a path containing a query separator never depends on a
    particular SQLAlchemy release's string escaping.

    Commits to an ``is_rebuildable`` mirror do not wait for the disk. A power cut
    can undo the last few, but each remains whole.

    Returns
    -------
    AsyncEngine
        The configured engine for the supplied SQLite URL.

    Raises
    ------
    ValueError
        If ``database_url`` does not select the async SQLite dialect.
    """
    url = make_url(database_url)
    if url.drivername != "sqlite+aiosqlite":
        raise ValueError

    pool = sa.StaticPool if url.query.get("mode") == "memory" else None
    engine = create_async_engine(url, connect_args={"timeout": 5.0}, poolclass=pool)

    @sa_event.listens_for(engine.sync_engine, "connect")
    def configure_connection(dbapi_connection: object, _: object) -> None:
        """Set SQLite pragmas before the connection's first transaction."""
        connection = typ.cast("sqlite3.Connection", dbapi_connection)
        connection.isolation_level = None
        cursor = connection.cursor()
        cursor.execute("PRAGMA busy_timeout=5000")
        if not is_read_only:
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA foreign_keys=ON")
        if is_rebuildable:
            cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.close()

    @sa_event.listens_for(engine.sync_engine, "invalidate")
    def rollback_cancelled(
        dbapi_connection: object, _: object, error: BaseException | None
    ) -> None:
        """Release a cancelled writer before SQLAlchemy discards its connection.

        SQLite can defer close while the cancellation traceback retains a
        pending cursor. For example, a catalogue read after a binding insert
        could then block the final stopped write until its busy timeout.
        """
        if isinstance(error, asyncio.CancelledError):
            # Preserve cancellation and let the pool terminate a broken driver.
            with contextlib.suppress(sqlite3.Error):
                typ.cast("sqlite3.Connection", dbapi_connection).rollback()

    @sa_event.listens_for(engine.sync_engine, "begin")
    def begin_transaction(connection: sa.Connection) -> None:
        """Make SQLAlchemy transaction boundaries explicit to SQLite."""
        # Shutdown and the generation barrier must reserve before reading.
        # Ordinary journal reads stay deferred.
        reserve = connection.get_execution_options().get("reserve_writer")
        connection.exec_driver_sql("BEGIN IMMEDIATE" if reserve else "BEGIN")

    return engine


def create_read_only_engine(database_url: str | URL) -> AsyncEngine:
    """Open a SQLite file that the caller must neither create nor change.

    The event log reader uses this, so a read before the first index leaves
    the state directory untouched. In-memory URLs are left as they are.

    Returns
    -------
    AsyncEngine
        An engine whose connections fail when the file is absent.
    """
    url = make_url(database_url)
    if url.database not in {None, "", ":memory:"} and url.query.get("mode") != "memory":
        # Preserve SQLite's URI escaping so the reader opens the writer's file.
        filename = url.database or ""
        is_uri = filename.startswith("file:") and asbool(url.query.get("uri", False))
        uri = filename if is_uri else Path(filename).absolute().as_uri()
        url = url.set(database=uri, query={**url.query, "mode": "ro", "uri": "true"})
    return create_engine(url, is_read_only=True)


def health_transaction(
    engine: AsyncEngine, state: str
) -> contextlib.AbstractAsyncContextManager[AsyncConnection]:
    """Reserve the journal writer for the one-shot stop before reading its fence.

    Returns
    -------
    contextlib.AbstractAsyncContextManager[AsyncConnection]
        For example, a peer stop can wait for a competing SQLite writer at
        BEGIN IMMEDIATE. A deferred read-to-write upgrade can fail instantly.
    """
    if state == "stopped":
        engine = engine.execution_options(reserve_writer=True)
    return engine.begin()


async def initialize_schema(engine: AsyncEngine) -> None:
    """Apply packaged migrations, or the source tree's canonical scripts."""
    package_root = Path(__file__).parents[1]
    packaged_migrations = package_root / "migrations"
    if packaged_migrations.is_dir():
        alembic_config = Config()
        script_location = packaged_migrations
    else:
        repository_root = package_root.parent
        alembic_config = Config(str(repository_root / "alembic.ini"))
        script_location = repository_root / "migrations"
    alembic_config.set_main_option("script_location", str(script_location))

    async with engine.begin() as connection:
        await connection.run_sync(_upgrade_schema, alembic_config)


async def verify_schema(engine: AsyncEngine) -> None:
    """Verify the database is at the expected Alembic head without writing.

    Raises
    ------
    RuntimeError
        If the Alembic version table is missing or out of date.
    """
    async with engine.connect() as connection:
        version_table = await connection.scalar(
            sa.text(
                "SELECT count(*) FROM sqlite_master "
                "WHERE type = 'table' AND name = 'alembic_version'"
            )
        )
        if version_table != 1:
            raise RuntimeError
        version = await connection.scalar(
            sa.text("SELECT version_num FROM alembic_version LIMIT 1")
        )
    if version != EXPECTED_SCHEMA_HEAD:
        raise RuntimeError


def _upgrade_schema(connection: sa.Connection, config: Config) -> None:
    """Run Alembic against the async engine's synchronous connection."""
    config.attributes["connection"] = connection
    command.upgrade(config, "head")


def sidecar_database_url(journal_database_url: str | URL, suffix: str) -> URL:
    """Derive a sibling SQLite sidecar URL while preserving in-memory URLs.

    For example, ``sqlite+aiosqlite:////tmp/journal.db`` with
    ``".annotations.sqlite3"`` maps to ``journal.db.annotations.sqlite3``.
    The returned URL object keeps a decoded database path intact regardless
    of the SQLAlchemy release.

    Returns
    -------
    sqlalchemy.engine.URL
        An SQLAlchemy SQLite URL for the independent sidecar database.
    """
    url = make_url(journal_database_url)
    if url.query.get("mode") == "memory":
        return url.set(database=":memory:", query={})
    if url.database is None or url.database in {"", ":memory:"}:
        return url
    sidecar_database = f"{url.database}{suffix}"
    return url.set(database=sidecar_database)


def _sqlite_error_code(error: OperationalError) -> int:
    """Return the SQLite primary result code for one operational error.

    Returns
    -------
    int
        SQLite error code, or zero for a non-SQLite or synthetic error.
    """
    if not isinstance(error.orig, sqlite3.OperationalError):
        return 0
    return int(getattr(error.orig, "sqlite_errorcode", 0))


def _is_retryable_open(error: OperationalError) -> bool:
    """Recognize SQLite lock contention that can clear after a short wait.

    Returns
    -------
    bool
        Whether the error carries a busy or locked SQLite result code.
    """
    return _sqlite_error_code(error) & 0xFF in {
        sqlite3.SQLITE_BUSY,
        sqlite3.SQLITE_LOCKED,
    }


async def retry_sidecar_initialization(
    operation: cabc.Callable[[], cabc.Awaitable[None]],
    *,
    operation_name: SidecarInitializeOperation,
    sidecar_suffix: str,
    diagnostics: SidecarRetryDiagnostics,
) -> None:
    """Run an idempotent sidecar setup step with bounded lock retries.

    For example, concurrent first opens can repeat table and column checks
    after the competing transaction commits. Retried attempts and exhaustion
    emit fixed-field warnings without disclosing the journal path.

    Raises
    ------
    sqlalchemy.exc.OperationalError
        If a non-retryable failure occurs or SQLite remains busy after five
        attempts.
    """
    for attempt in range(SIDECAR_INITIALIZE_ATTEMPTS):
        try:
            await operation()
        except OperationalError as error:
            error_code = _sqlite_error_code(error)
            if not _is_retryable_open(error):
                raise
            if attempt + 1 >= SIDECAR_INITIALIZE_ATTEMPTS:
                diagnostics.record(operation_name, "exhausted")
                _LOGGER.warning(
                    f"sidecar_initialize_exhausted operation={operation_name} "
                    f"sidecar_suffix={sidecar_suffix} attempt={attempt + 1} "
                    f"sqlite_error_code={error_code}",
                )
                raise
            diagnostics.record(operation_name, "retry")
            _LOGGER.warning(
                f"sidecar_initialize_retry operation={operation_name} "
                f"sidecar_suffix={sidecar_suffix} attempt={attempt + 1} "
                f"sqlite_error_code={error_code}",
            )
            # WAL setup and read-to-write upgrades can contend before the
            # idempotent DDL commits. Yield so the other connection finishes.
            await asyncio.sleep(0.05)
        else:
            return


async def ensure_sidecar_table(
    engine: AsyncEngine,
    table: sa.Table,
    *,
    sidecar_suffix: str = "unknown",
    diagnostics: SidecarRetryDiagnostics,
) -> None:
    """Create a sidecar table safely across concurrent first opens."""

    async def create_table() -> None:
        """Create the table idempotently inside one transaction."""
        async with engine.begin() as connection:
            await connection.execute(sa.schema.CreateTable(table, if_not_exists=True))

    await retry_sidecar_initialization(
        create_table,
        operation_name="ensure_sidecar_table",
        sidecar_suffix=sidecar_suffix,
        diagnostics=diagnostics,
    )


async def seed_collector_state(engine: AsyncEngine, workspace_id: str) -> None:
    """Insert the initial stopped collector-state row if it is absent."""
    async with engine.begin() as connection:
        await connection.execute(
            sa.text(
                "INSERT OR IGNORE INTO collector_state "
                "(workspace_id, generation, state, last_error, "
                "last_received_at, last_event_id) "
                "VALUES (:workspace_id, 0, 'stopped', NULL, NULL, 0)"
            ),
            {"workspace_id": workspace_id},
        )


class SidecarDatabase:
    """Manage lifecycle for an independent workspace-scoped SQLite sidecar."""

    def __init__(
        self,
        journal_database_url: str | URL,
        workspace_id: str,
        *,
        suffix: str,
        table: sa.Table,
    ) -> None:
        """Create an unopened sidecar engine derived from the journal URL."""
        self.workspace_id = workspace_id
        self._suffix = suffix
        self._table = table
        self.retry_diagnostics = SidecarRetryDiagnostics()
        self._engine: AsyncEngine = create_engine(
            sidecar_database_url(journal_database_url, suffix)
        )
        self._initialized = False

    async def initialize(self) -> None:
        """Create the sidecar table safely across concurrent first opens."""
        if self._initialized:
            return
        await ensure_sidecar_table(
            self._engine,
            self._table,
            sidecar_suffix=self._suffix,
            diagnostics=self.retry_diagnostics,
        )
        self._initialized = True

    async def close(self) -> None:
        """Dispose the sidecar engine while leaving committed rows intact."""
        await self._engine.dispose()
        self._initialized = False

    def _require_initialized(self) -> None:
        """Reject sidecar operations before initialization or after disposal.

        Raises
        ------
        RuntimeError
            If ``initialize`` has not completed for this engine lifecycle.
        """
        if not self._initialized:
            raise RuntimeError
