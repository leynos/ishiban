"""Check who owns a shared Studio sync when requests and caches go away."""

import asyncio
import typing as typ
from unittest import mock

import pytest
from studio_support import linked_reader, studio_service

from ishiban.storage.remote_cache import RemoteCacheStore
from ishiban.studio_flights import SyncFlights
from ishiban.studio_lody import SyncOutcome

if typ.TYPE_CHECKING:
    import pathlib

    from ishiban.storage.remote_cache import SyncWatermark

_KEY = ("lody_machines", "ws-1")
_REFRESHED = SyncOutcome(freshness="refreshed")


@pytest.mark.asyncio
async def test_a_failure_after_the_last_waiter_left_stays_quiet(
    tmp_path: pathlib.Path,
) -> None:
    """An unread error would print unredacted, with its traceback."""
    reports: list[dict[str, object]] = []
    loop = asyncio.get_running_loop()
    loop.set_exception_handler(lambda _loop, context: reports.append(context))
    started, release = asyncio.Event(), asyncio.Event()

    async def _fail() -> SyncOutcome:
        """Hold the sync open, then fail it.

        Raises
        ------
        OSError
            Always, once released.
        """
        started.set()
        await release.wait()
        message = "private path"
        raise OSError(message)

    flights = SyncFlights(RemoteCacheStore(tmp_path))
    waiter = asyncio.create_task(flights.run(_KEY, _fail))
    await started.wait()
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    release.set()
    for _ in range(5):
        await asyncio.sleep(0)
    assert not reports, "The owner reads the error that no request can."


@pytest.mark.asyncio
async def test_a_failure_still_reaches_its_waiter(tmp_path: pathlib.Path) -> None:
    """Reading the error for asyncio must not hide it from a live request."""
    flights = SyncFlights(RemoteCacheStore(tmp_path))
    failing = mock.AsyncMock(side_effect=OSError("disk"))
    with pytest.raises(OSError, match="disk"):
        await flights.run(_KEY, failing)


@pytest.mark.asyncio
async def test_no_sync_starts_between_close_and_reopen(tmp_path: pathlib.Path) -> None:
    """A read that resumes during a rebuild must not fill the discarded cache."""
    cache = RemoteCacheStore(tmp_path)
    await cache.initialize()
    flights = SyncFlights(cache)
    runner = mock.AsyncMock(return_value=_REFRESHED)
    try:
        await flights.close()
        with pytest.raises(InterruptedError):
            await flights.run(_KEY, runner)
        runner.assert_not_awaited()
        flights.reopen()
        outcome = await flights.run(_KEY, runner)
        assert outcome.freshness == "refreshed", "Sync into the new cache."
    finally:
        await cache.close()


@pytest.mark.asyncio
async def test_a_suspended_read_cannot_fill_the_discarded_cache(
    tmp_path: pathlib.Path,
) -> None:
    """Resume a read during the rebuild, which must sync only afterwards."""
    reader = linked_reader("leynos/ishiban")
    service = studio_service(tmp_path / "cache", reader)
    suspended, resume = asyncio.Event(), asyncio.Event()
    sync = mock.AsyncMock(return_value=_REFRESHED)
    discard, read_watermark = service.cache.discard, service.cache.read_watermark

    async def _suspend(kind: str, scope: str) -> SyncWatermark | None:
        """Hold the first storage call open until the rebuild is under way.

        Returns
        -------
        SyncWatermark or None
            Stored watermark.
        """
        watermark = await read_watermark(kind, scope)
        if not suspended.is_set():
            suspended.set()
            await resume.wait()
        return watermark

    async def _discard() -> None:
        """Let the suspended read run before the files go."""
        resume.set()
        for _ in range(5):
            await asyncio.sleep(0)
        sync.assert_not_awaited()
        await discard()

    try:
        await service.initialize()
        with (
            mock.patch.object(reader, "sync_dispatch_catalogues", sync),
            mock.patch.object(service.cache, "read_watermark", _suspend),
            mock.patch.object(service.cache, "discard", _discard),
        ):
            waiting = asyncio.create_task(service.get_lody_catalogues())
            await suspended.wait()
            await service.rebuild_cache(service.cache.engine)
            reply = await waiting
        assert reply.payload["errorCategory"] is None, "Read again from the start."
        sync.assert_awaited_once()
    finally:
        await service.close()
