"""Hold the event log's read-only boundary and its indexer's diagnostics."""

import asyncio
import contextlib
import sqlite3
import typing as typ
from unittest import mock

import msgspec
import pytest
import sqlalchemy as sa
from diagnostic_assertions import is_allowed_warning
from falcon import testing
from sqlalchemy.exc import OperationalError, ProgrammingError
from storage_support import EventOptions, envelope, ingest_creations, opened_store

from ishiban import collector_log, diagnostics
from ishiban.api import create_app
from ishiban.cli import database_url
from ishiban.collector_log import LogPacing, log_worker
from ishiban.domain import CatalogueEntry, ObservedSession
from ishiban.event_log import LogIndexError, LogQuery, LogUnavailableError
from ishiban.storage import Store, event_log
from ishiban.storage.database import create_read_only_engine
from ishiban.storage.event_log_reader import LogReader

if typ.TYPE_CHECKING:
    from pathlib import Path


def _sidecar_files(directory: Path) -> list[str]:
    """List the event log's files, including SQLite companions.

    Returns
    -------
    list
        Sorted file names.
    """
    return sorted(path.name for path in directory.glob("*.log.sqlite3*"))


async def _refused(store: Store) -> None:
    """Expect the port and the route to report a retryable unavailability."""
    with pytest.raises(LogUnavailableError):
        await store.log.reader.page(LogQuery())
    async with testing.ASGIConductor(create_app(store)) as client:
        response = await client.get("/api/v1/event-log")
    assert response.status_code == 503, "Report the index as unavailable."
    assert response.headers["retry-after"] == "5", "Ask the browser to retry."


@pytest.mark.asyncio
async def test_a_read_before_indexing_creates_nothing(tmp_path: Path) -> None:
    """Neither the port nor the route may write the collector's sidecar."""
    async with opened_store(tmp_path) as store:
        await _refused(store)
    assert not _sidecar_files(tmp_path), "A query must not create the sidecar."


@pytest.mark.asyncio
@pytest.mark.parametrize("is_uri", [False, True], ids=["path", "uri"])
async def test_the_reader_cannot_change_the_index(
    tmp_path: Path, *, is_uri: bool
) -> None:
    """A published index refuses writes, even in an unusual directory."""
    directory = tmp_path / "a ?#% dir"
    directory.mkdir()
    journal = database_url(directory)
    if is_uri:
        journal = journal.set(
            database=(directory / "journal.db").as_uri(), query={"uri": "true"}
        )
    store = Store(journal, "w1")
    await store.initialize()
    await store.log.writer.collect_batch()
    assert (await store.log.reader.page(LogQuery())).entries == (), "Readable."
    assert _sidecar_files(directory), "The collector wrote beside the journal."
    path = next(directory.glob("*.log.sqlite3"))
    url = journal.set(database=path.as_uri() if is_uri else str(path))
    engine = create_read_only_engine(url)
    with pytest.raises(OperationalError, match="readonly"):
        async with engine.begin() as db:
            await db.exec_driver_sql("DELETE FROM progress")
    await engine.dispose()
    await store.close()


@pytest.mark.asyncio
async def test_an_unreadable_row_is_named_and_not_skipped(tmp_path: Path) -> None:
    """A poison row keeps the checkpoint and identifies itself."""
    async with opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        await store.log.writer.collect_batch()
        committed = store.log.writer.indexed_through
        for sequence in (1, 2):
            session = ObservedSession(session_id="s1")
            event = envelope(sequence, options=EventOptions(session=session))
            await store.ingest(event, generation)
        async with store._engine.begin() as db:
            await db.exec_driver_sql(
                "UPDATE source_events SET projection_json='[' "
                "WHERE id=(SELECT max(id) FROM source_events)"
            )
        for _ in range(2):
            with pytest.raises(LogIndexError) as failed:
                await store.log.writer.collect_batch()
            async with store._engine.connect() as db:
                last = await db.scalar(sa.text("SELECT max(id) FROM source_events"))
            assert failed.value.journal_id == last, "Name the unreadable row."
            assert failed.value.after == committed, "Keep the committed checkpoint."


@pytest.mark.asyncio
async def test_a_corrupt_index_is_unavailable(tmp_path: Path) -> None:
    """Damage gives the same retryable response as a missing index."""
    async with opened_store(tmp_path) as store:
        path = tmp_path / "ishiban.sqlite3.log.sqlite3"
        path.write_bytes(b"not a database" * 100)
        await _refused(store)


@pytest.mark.asyncio
async def test_an_unrelated_database_error_propagates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only storage failures that make the sidecar unreadable become 503s."""
    async with opened_store(tmp_path) as store:
        await store.log.writer.collect_batch()
        error = ProgrammingError("SELECT invalid", {}, RuntimeError("bad query"))
        monkeypatch.setattr(LogReader, "_read", mock.AsyncMock(side_effect=error))
        with pytest.raises(ProgrammingError) as raised:
            await store.log.reader.page(LogQuery())
    assert raised.value is error, (
        "Preserve database errors unrelated to sidecar availability."
    )


@pytest.mark.asyncio
async def test_a_locked_index_is_unavailable_and_retryable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A SQLite busy result maps to the retryable API response."""
    async with opened_store(tmp_path) as store:
        await store.log.writer.collect_batch()
        cause = sqlite3.OperationalError("database is locked")
        cause.sqlite_errorcode = sqlite3.SQLITE_BUSY
        error = OperationalError("SELECT", {}, cause)
        monkeypatch.setattr(LogReader, "_read", mock.AsyncMock(side_effect=error))
        await _refused(store)


@pytest.mark.asyncio
async def test_a_refused_read_is_logged_once_until_it_recovers(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Repeated reads repeat neither the warning nor the recovery."""
    caplog.set_level("INFO", "ishiban.event_log_api")
    async with (
        opened_store(tmp_path) as store,
        testing.ASGIConductor(create_app(store)) as client,
    ):
        for _ in range(2):
            assert (await client.get("/api/v1/event-log")).status_code == 503, "Wait."
        await store.log.writer.collect_batch()
        for _ in range(2):
            assert (await client.get("/api/v1/event-log")).status_code == 200, "Read."
    name = "ishiban.event_log_api"
    assert [r.getMessage() for r in caplog.records if r.name == name] == [
        "operation=event_log.read outcome=unavailable error_class=OperationalError",
        "operation=event_log.read outcome=recovered",
    ], "Report each change once."


@pytest.mark.asyncio
async def test_an_index_of_another_version_is_built_again(tmp_path: Path) -> None:
    """Old tables are replaced from the journal, with nothing lost or repeated."""
    async with opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        await ingest_creations(store, generation, 3)
        await store.log.writer.collect_batch()
        path = tmp_path / "ishiban.sqlite3.log.sqlite3"
        with contextlib.closing(sqlite3.connect(path)) as index, index:
            index.execute("DROP TABLE words")
            index.execute("CREATE VIRTUAL TABLE words USING fts5(body)")
            index.execute("PRAGMA user_version=0")
    async with opened_store(tmp_path) as store:
        with mock.patch.object(event_log, "_LOGGER") as logger:
            await store.log.writer.collect_batch()
            await store.log.writer.collect_batch()
        logger.info.assert_called_once_with(
            "operation=event_log.index outcome=rebuilding old_version=0 new_version=1"
        )
        assert await _found(store, "observed") == ["First observed"] * 3, "Rebuild."
        with contextlib.closing(sqlite3.connect(path)) as index:
            table = index.execute("SELECT sql FROM sqlite_schema WHERE name='words'")
            assert "categories" in table.fetchone()[0], "Use the present tokenizer."


@pytest.mark.asyncio
async def test_an_in_memory_store_reads_its_own_log() -> None:
    """Both sides of the log share one database that belongs to one store."""
    first, second = (Store("sqlite+aiosqlite:///:memory:", "w1") for _ in range(2))
    async with contextlib.AsyncExitStack() as stack:
        for store in (first, second):
            stack.push_async_callback(store.close)
            await store.initialize()
            await store.log.writer.collect_batch()
        generation = await first.begin_generation()
        await ingest_creations(first, generation, 2)
        await first.log.writer.collect_batch()
        assert len(await _found(first, "observed")) == 2, "Read what was indexed."
        assert await _found(second, "observed") == [], "Keep stores apart."


async def _found(store: Store, search: str) -> list[str]:
    """Search the index.

    Returns
    -------
    list
        Details of the matching entries, newest first.
    """
    page = await store.log.reader.page(LogQuery(search=search))
    return [entry.detail for entry in page.entries]


@pytest.mark.asyncio
async def test_reading_pages_changes_neither_database(tmp_path: Path) -> None:
    """Pages from the port and the route commit nothing to either file."""
    async with opened_store(tmp_path) as store, contextlib.AsyncExitStack() as stack:
        generation = await store.begin_generation()
        await store.log.writer.collect_batch()
        witnesses = [
            stack.enter_context(contextlib.closing(sqlite3.connect(tmp_path / name)))
            for name in ("ishiban.sqlite3", "ishiban.sqlite3.log.sqlite3")
        ]

        def versions() -> list[int]:
            """Read the numbers that change when another connection commits.

            Returns
            -------
            list
                One data version for each file.
            """
            return [
                witness.execute("PRAGMA data_version").fetchone()[0]
                for witness in witnesses
            ]

        empty = versions()
        await ingest_creations(store, generation, 3)
        await store.log.writer.collect_batch()
        before = versions()
        changed = [old != new for old, new in zip(empty, before, strict=True)]
        assert changed == [True, True], "Each witness must see a real write."
        assert len((await store.log.reader.page(LogQuery())).entries) == 3, "Read."
        async with testing.ASGIConductor(create_app(store)) as client:
            response = await client.get("/api/v1/event-log")
        assert response.status_code == 200, "Read through the route."
        assert versions() == before, "A read must not commit."


def _catalogue(repo: str | None, config: str | None) -> CatalogueEntry:
    """Describe one session with the labels under test.

    Returns
    -------
    CatalogueEntry
        An unclassified session.
    """
    return CatalogueEntry(
        session_id="s1",
        machine_id="machine",
        title="Example",
        archived=False,
        repo_full_name=repo,
        branch_name=None,
        pull_requests=[],
        stage="unclassified",
        stage_reason="",
        agent_config_id=config,
    )


@pytest.mark.asyncio
async def test_search_follows_inherited_labels(tmp_path: Path) -> None:
    """An entry is found by the labels it shows, not only those it was born with."""
    async with opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        await store.catalogue(_catalogue(None, None), generation)
        await store.log.writer.collect_batch()
        await store.catalogue(_catalogue("org/earlier", "alpha"), generation)
        await store.log.writer.collect_batch()
        assert await _found(store, "earlier alpha") == ["First observed"], (
            "Match the labels the creation now shows."
        )
        archived = msgspec.structs.replace(
            _catalogue("org/later", "alpha"), archived=True
        )
        await store.catalogue(archived, generation)
        await store.log.writer.collect_batch()
        assert await _found(store, "earlier") == [], "Drop the stale inherited label."
        assert await _found(store, "later") == [
            "Observed archived",
            "First observed",
        ], "Match the current inherited label and the entry's own."
        await store.catalogue(_catalogue("org/newest", "alpha"), generation)
        await store.log.writer.collect_batch()
        assert await _found(store, "later") == ["Observed archived"], (
            "Keep a non-empty historical label."
        )


class _Flaky:
    """Fail twice, then drain one pending batch and stay current."""

    indexed_through = 7

    def __init__(self) -> None:
        """Count calls and signal once the worker is idle."""
        self.calls = 0
        self.idle = asyncio.Event()

    async def collect_batch(self) -> bool:
        """Script the outcomes of successive batches.

        Returns
        -------
        bool
            Whether another batch is pending.

        Raises
        ------
        LogIndexError
            On the first two calls.
        """
        self.calls += 1
        if self.calls <= 2:
            raise LogIndexError(5, 6) from OSError("/private/path")
        if self.calls >= 6:
            self.idle.set()
        return self.calls == 3


@pytest.mark.asyncio
async def test_the_worker_reports_failure_recovery_and_backfill(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each record locates the problem without repeating private text."""
    logger = mock.Mock()
    monkeypatch.setattr(collector_log, "_LOGGER", logger)
    mirror = _Flaky()
    async with log_worker(mirror, LogPacing(retry=0, idle=0)):
        async with asyncio.timeout(5):
            await mirror.idle.wait()
    warnings = [call.args[0] for call in logger.warning.call_args_list]
    assert warnings == [
        "operation=event_log.index outcome=unavailable error_class=OSError "
        f"after=5 journal_id=6 attempt={attempt} failures={attempt} retry_seconds=0"
        for attempt in (1, 2)
    ], "Report the class, position and attempt, never the private message."
    assert all(is_allowed_warning("ishiban.collector_log", w) for w in warnings), (
        "ADR 0011 must allow the warning."
    )
    assert [call.args[0] for call in logger.info.call_args_list] == [
        (
            "operation=event_log.index outcome=recovered "
            "indexed_through=7 batches=1 failures=2"
        ),
        (
            "operation=event_log.index outcome=caught_up "
            "indexed_through=7 batches=2 failures=2"
        ),
    ], "Report recovery and the first backfill once each."
    assert "ishiban.collector_log" in diagnostics.known_logger_names(), (
        "The level policy must name the logger."
    )


def test_a_failure_without_a_cause_uses_the_exception_category(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A cause-less index error still has a bounded diagnostic class."""
    logger = mock.Mock()
    monkeypatch.setattr(collector_log, "_LOGGER", logger)
    tally = collector_log._Tally()
    tally.failed(LogIndexError(5, 6), retry=0)
    logger.warning.assert_called_once_with(
        "operation=event_log.index outcome=unavailable error_class=Exception "
        "after=5 journal_id=6 attempt=1 failures=1 retry_seconds=0"
    )
