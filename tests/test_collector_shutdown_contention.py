"""Exercise the final health write against a second real SQLite writer.

The collector must persist a confirmed stop under brief contention without
retrying indefinitely when the database remains busy.
"""

import asyncio
import contextlib
import sqlite3
import typing as typ

import pytest
from sqlalchemy import event
from storage_support import opened_store

from ishiban import diagnostics
from ishiban.collector_retry import stop_if_confirmed

if typ.TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.asyncio
async def test_shutdown_waits_for_a_brief_writer(tmp_path: Path) -> None:
    """Acquire the writer slot before reading the generation, then commit once."""
    async with opened_store(tmp_path) as store:
        await store.health("catalogue_ready", await store.begin_generation())
        before = await store.current_cursor()
        with contextlib.closing(sqlite3.connect(tmp_path / "ishiban.sqlite3")) as busy:
            busy.execute("BEGIN IMMEDIATE")

            def release_on_reservation(
                _connection: object, _cursor: object, statement: str, *_args: object
            ) -> None:
                """Release only when SQLite is asked to reserve the writer slot."""
                if statement == "BEGIN IMMEDIATE":
                    asyncio.get_running_loop().call_soon(busy.rollback)

            engine = store._engine.sync_engine
            event.listen(engine, "before_cursor_execute", release_on_reservation)
            try:
                await stop_if_confirmed(store, 1, has_confirmed_generation=True)
            finally:
                event.remove(engine, "before_cursor_execute", release_on_reservation)
        collector = typ.cast("dict[str, object]", (await store.snapshot())["collector"])
        assert collector["state"] == "stopped", "Stop the confirmed worker."
        assert await store.current_cursor() == before + 1, "Publish one stop."
        await store.begin_generation()
        current = await store.snapshot()
        with pytest.raises(ValueError, check=lambda error: type(error) is ValueError):
            await stop_if_confirmed(store, 1, has_confirmed_generation=True)
        assert await store.snapshot() == current, "Never stop a replacement worker."


@pytest.mark.asyncio
async def test_shutdown_reports_persistent_contention(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A permanently busy database cannot turn cancellation into an endless retry."""
    async with opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        before = await store.snapshot()
        caplog.clear()
        with contextlib.closing(sqlite3.connect(tmp_path / "ishiban.sqlite3")) as busy:
            busy.execute("BEGIN IMMEDIATE")
            async with asyncio.timeout(8):
                await stop_if_confirmed(
                    store, generation, has_confirmed_generation=True
                )
        diagnostics.get_logger("root").flush_handlers()
        assert caplog.messages == [
            "Collector stopped health could not be persisted."
        ], "Report the failed final write once without exposing a database path."
        assert await store.snapshot() == before, "Do not claim an uncommitted stop."


@pytest.mark.asyncio
async def test_cancelled_journal_read_releases_preceding_write(tmp_path: Path) -> None:
    """A cancelled cursor must not retain the writer slot during SIGINT cleanup."""
    async with opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        await store.health("catalogue_ready", generation)
        engine = store.journal("local").engine

        async def interrupted_publication() -> None:
            """Cancel the SELECT after the transaction has acquired the writer."""
            async with engine.begin() as connection:
                await connection.exec_driver_sql(
                    "UPDATE collector_state SET state='following'"
                )
                await connection.exec_driver_sql("SELECT state FROM collector_state")

        worker = asyncio.create_task(interrupted_publication())

        def cancel_read(
            _connection: object, _cursor: object, statement: str, *_args: object
        ) -> None:
            """Interrupt cursor execution before the worker can consume its row."""
            if statement == "SELECT state FROM collector_state":
                asyncio.get_running_loop().call_soon(worker.cancel)

        event.listen(engine.sync_engine, "before_cursor_execute", cancel_read)
        try:
            await worker
        except asyncio.CancelledError:
            # The exception is still live during the collector's finally block.
            await stop_if_confirmed(store, generation, has_confirmed_generation=True)
        else:
            pytest.fail("The journal query must have been cancelled.")
        finally:
            event.remove(engine.sync_engine, "before_cursor_execute", cancel_read)
        collector = typ.cast("dict[str, object]", (await store.snapshot())["collector"])
        assert collector["state"] == "stopped", "A retained cursor cannot block stop."
