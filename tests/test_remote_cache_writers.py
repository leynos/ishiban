"""Verify that a cache write cannot fail because another writer went first."""

import contextlib
import datetime as dt
import sqlite3
import typing as typ

import pytest
from sqlalchemy import event
from studio_support import linked_reader, studio_service

from ishiban.roadmap_resolution import RoadmapKey
from ishiban.storage.remote_cache import REMOTE_CACHE_FILENAME, RemoteCacheStore
from ishiban.storage.remote_cache_clock import CacheClock
from ishiban.storage.remote_cache_roadmaps import SharedPublications

if typ.TYPE_CHECKING:
    import pathlib

    from sqlalchemy import Connection

_GITHUB = "https://api.github.com"
_CHANGES = ("INSERT", "UPDATE", "DELETE")


def _peer_clock(database: pathlib.Path) -> CacheClock:
    """Let another process try to write whenever the cache asks for the time.

    Returns
    -------
    CacheClock
        A clock that shows the real time after each attempt.
    """

    def read() -> dt.datetime:
        """Attempt one write, as the collector may between two statements.

        Returns
        -------
        datetime.datetime
            The current time.
        """
        with (
            contextlib.closing(sqlite3.connect(database, timeout=0)) as peer,
            # A reserved writer makes the peer wait. This one gives up instead.
            contextlib.suppress(sqlite3.OperationalError),
            peer,
        ):
            peer.execute("UPDATE cache_meta SET updated_at = 'peer'")
        return dt.datetime.now(dt.UTC)

    return CacheClock(read)


@pytest.mark.asyncio
async def test_another_writer_cannot_break_an_identity_check(
    tmp_path: pathlib.Path,
) -> None:
    """A commit between the check's read and its write must not refuse the write."""
    cache = RemoteCacheStore(
        tmp_path, clock=_peer_clock(tmp_path / REMOTE_CACHE_FILENAME)
    )
    await cache.initialize()
    try:
        for _ in range(2):
            assert not await cache.ensure_github_app_id(6169224, _GITHUB), (
                "Keep the cache for the same App."
            )
        assert await cache.meta_value("github_app_id") == "6169224", "Store the App."
    finally:
        await cache.close()


@pytest.mark.asyncio
async def test_every_studio_write_reserves_the_writer(tmp_path: pathlib.Path) -> None:
    """SQLite lets a reserved writer wait, but refuses a late one at once."""
    service = studio_service(tmp_path, linked_reader("leynos/ishiban"))
    await service.initialize()
    modes: dict[int, str] = {}
    writes: list[tuple[str, str]] = []

    def record(connection: Connection, *details: object) -> None:
        """Pair each changing statement with the transaction that holds it."""
        statement = str(details[1]).strip()
        if statement.startswith("BEGIN"):
            modes[id(connection)] = statement
        elif statement.startswith(_CHANGES):
            writes.append((modes[id(connection)], statement[:60]))

    engine = service.cache.engine.sync_engine
    event.listen(engine, "before_cursor_execute", record)
    try:
        await service.get_issues(repository="leynos/ishiban", force_refresh=True)
        key = RoadmapKey("leynos/ishiban", "1" * 40, "a" * 64)
        publications = SharedPublications(service.cache, service.cache.clock.now_iso())
        await publications.save(key, None)
        await publications.forget(key.repository)
    finally:
        event.remove(engine, "before_cursor_execute", record)
        await service.close()
    assert any("roadmap_exports" in statement for _, statement in writes), (
        "Fill the cache."
    )
    late = {statement for mode, statement in writes if mode != "BEGIN IMMEDIATE"}
    assert not late, "Reserve the writer before the first statement."
