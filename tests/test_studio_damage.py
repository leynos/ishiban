"""Check that a cache damaged after startup is rebuilt by the next read."""

import asyncio
import logging
import pathlib
import sqlite3
import typing as typ
from unittest import mock

import pytest
from sqlalchemy.exc import DatabaseError, OperationalError
from studio_support import linked_reader, studio_service

from ishiban import studio_service as service_module
from ishiban.storage.remote_cache import RemoteCacheStore
from ishiban.studio_responses import StudioResponse

if typ.TYPE_CHECKING:
    from ishiban.studio_lody import SyncOutcome
    from ishiban.studio_service import StudioService

_REPO = "leynos/ishiban"


def _error(kind: type[DatabaseError], code: int) -> DatabaseError:
    """Wrap one SQLite result code as SQLAlchemy reports it.

    Returns
    -------
    sqlalchemy.exc.DatabaseError
        Error that carries the original code.
    """
    original = sqlite3.DatabaseError("scripted")
    original.sqlite_errorcode = code
    return kind("SELECT 1", {}, original)


async def _issue_count(service: StudioService) -> int:
    """Count the issues that one list read returns.

    Returns
    -------
    int
        Number of issues in the reply.
    """
    reply = await service.get_issues(repository=_REPO)
    issues = reply.payload["issues"]
    assert isinstance(issues, list), "Expected a list."
    return len(issues)


def _resets(caplog: pytest.LogCaptureFixture) -> int:
    """Count the logged cache resets.

    Returns
    -------
    int
        Number of reset warnings.
    """
    return [record.getMessage() for record in caplog.records].count(
        "Remote cache reset category=storage"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("readers", [1, 3])
async def test_damage_found_by_a_read_rebuilds_the_cache_once(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture, readers: int
) -> None:
    """Overwrite the live file, then read it as the browser would."""
    service = studio_service(tmp_path / "cache", linked_reader(_REPO))
    try:
        assert await _issue_count(service) == 1, "Start warm."
        await service.cache.engine.dispose()
        path = service.cache.db_path
        path.with_name(f"{path.name}-wal").unlink(missing_ok=True)
        path.write_bytes(path.read_bytes()[:100] + b"\xff" * 200_000)
        with caplog.at_level(logging.WARNING):
            counts = await asyncio.gather(
                *(_issue_count(service) for _ in range(readers))
            )
        assert counts == [1] * readers, "Serve each request from the new cache."
        assert _resets(caplog) == 1, "Concurrent reads share one rebuild."
        assert await service.cache.meta_value("github_app_id") is not None, (
            "Bind the new cache, so that another App can never inherit its rows."
        )
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_a_rebuild_accepts_files_that_sqlite_removed(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A closing connection can delete the WAL just before the rebuild does."""
    cache = RemoteCacheStore(tmp_path)
    await cache.initialize()
    await cache.close()
    wal = cache.db_path.with_name(f"{cache.db_path.name}-wal")
    wal.touch()
    unlink = pathlib.Path.unlink

    def _lose_the_race(path: pathlib.Path, *, missing_ok: bool = False) -> None:
        """Let SQLite win once, immediately before the requested removal."""
        if path == wal:
            unlink(path, missing_ok=True)
        unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(pathlib.Path, "unlink", _lose_the_race)
    await cache.discard()
    assert not cache.db_path.exists(), "Remove the damaged database."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "is_rebuilt"),
    [
        (_error(DatabaseError, sqlite3.SQLITE_CORRUPT_INDEX), True),
        (_error(OperationalError, sqlite3.SQLITE_BUSY), False),
    ],
    ids=["extended-corrupt-code", "locked"],
)
async def test_only_damage_discards_the_cache(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
    error: DatabaseError,
    *,
    is_rebuilt: bool,
) -> None:
    """A lock reaches the caller with every cached row still in place."""
    service = studio_service(tmp_path / "cache", linked_reader(_REPO))
    try:
        await _issue_count(service)
        read = service_module.list_cached_issues
        failing = mock.AsyncMock(
            side_effect=[error, *[mock.DEFAULT] * 2], wraps=read, return_value=[]
        )
        with (
            caplog.at_level(logging.WARNING),
            mock.patch.object(service_module, "list_cached_issues", failing),
        ):
            outcome = await asyncio.gather(
                service.get_issues(repository=_REPO), return_exceptions=True
            )
        expected = StudioResponse if is_rebuilt else DatabaseError
        assert isinstance(outcome[0], expected), "Retry only after damage."
        assert _resets(caplog) == int(is_rebuilt), "Keep the cache through a lock."
        assert await _issue_count(service) == 1, "Studio stays readable."
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_rebuild_releases_a_request_that_waits_for_a_sync(
    tmp_path: pathlib.Path,
) -> None:
    """Stopping a sync ends its work, and the waiting request reads again."""
    reader = linked_reader(_REPO)
    service = studio_service(tmp_path / "cache", reader)
    started = asyncio.Event()

    blocked: list[bool] = []
    finish = reader.sync_workspace_repositories

    async def _hang_once(cache: RemoteCacheStore, ws: str, slug: str) -> SyncOutcome:
        """Hold the first sync open until the rebuild cancels it.

        Returns
        -------
        SyncOutcome
            Outcome of the second sync.
        """
        if not started.is_set():
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                pending = cache.roadmap_access.begin_roadmap_read(_REPO)
                blocked.append(pending.is_revoked)
        return await finish(cache, ws, slug)

    try:
        await service.initialize()
        with mock.patch.object(reader, "sync_workspace_repositories", _hang_once):
            waiting = asyncio.create_task(service.get_repositories())
            await started.wait()
            await service.rebuild_cache(service.cache.engine)
            reply = await waiting
        assert blocked == [True], "Stop reads before draining syncs."
        assert reply.payload["errorCategory"] is None, "Read again from the start."
        assert reply.payload["repositories"], "Fill the new cache."
    finally:
        await service.close()
