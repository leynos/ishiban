"""Check who owns a shared Studio sync when requests and caches go away."""

import asyncio
import collections
import typing as typ
from unittest import mock

import pytest
from diagnostic_assertions import assert_warning_contract
from studio_support import linked_reader, studio_service

from ishiban.lody_usage import REUSED
from ishiban.storage.remote_cache import RemoteCacheStore, SyncWatermark
from ishiban.storage.remote_cache_watermarks import put_watermark
from ishiban.studio_flights import SyncFlights
from ishiban.studio_lody import SyncOutcome

if typ.TYPE_CHECKING:
    import pathlib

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
@pytest.mark.parametrize(
    ("failure", "category"),
    [
        (SyncOutcome(freshness="stale", error_category="cli"), "cli"),
        (RuntimeError("private path"), "unexpected"),
    ],
    ids=["reported", "unexpected"],
)
async def test_a_failure_is_logged_once_after_its_request_left(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
    failure: SyncOutcome | RuntimeError,
    category: str,
) -> None:
    """Nobody waits for the result, but operators still learn of the failure."""
    reader = linked_reader("leynos/ishiban")
    service = studio_service(tmp_path / "cache", reader)
    started, release = asyncio.Event(), asyncio.Event()

    async def _fail(*_args: object) -> SyncOutcome:
        """Hold the sync open, then report or raise the failure.

        Returns
        -------
        SyncOutcome
            Redacted failure.
        """
        started.set()
        await release.wait()
        return await mock.AsyncMock(side_effect=[failure])()

    try:
        with mock.patch.object(reader, "sync_dispatch_catalogues", _fail):
            waiter = asyncio.create_task(service.get_lody_catalogues())
            await started.wait()
            waiter.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiter
            assert not caplog.records, "The sync has not failed yet."
            running = asyncio.all_tasks() - {asyncio.current_task()}
            release.set()
            await asyncio.wait(running, timeout=10)
    finally:
        await service.close()
    message = f"Studio Lody catalogue unavailable category={category}"
    assert_warning_contract(
        caplog, [("ishiban.studio_service", message)], secrets=["private path"]
    )


async def _two_waiters(
    flights: SyncFlights, release: asyncio.Event
) -> tuple[mock.AsyncMock, list[asyncio.Task[SyncOutcome]]]:
    """Let two requests join one sync that waits for ``release``.

    Returns
    -------
    tuple
        Runner that counts its calls, and the waiting requests.
    """

    async def _hold() -> SyncOutcome:
        """Finish only once released.

        Returns
        -------
        SyncOutcome
            Shared outcome.
        """
        started.set()
        await release.wait()
        return _REFRESHED

    started = asyncio.Event()
    runner = mock.AsyncMock(side_effect=_hold)
    waiters = [asyncio.create_task(flights.run(_KEY, runner)) for _ in range(2)]
    await started.wait()
    return runner, waiters


@pytest.mark.asyncio
async def test_one_cancelled_request_leaves_the_sync_to_the_other(
    tmp_path: pathlib.Path,
) -> None:
    """Closing one browser tab must not fail the read of another."""
    cache = RemoteCacheStore(tmp_path)
    await cache.initialize()
    release = asyncio.Event()
    try:
        runner, (leaving, staying) = await _two_waiters(SyncFlights(cache), release)
        leaving.cancel()
        with pytest.raises(asyncio.CancelledError):
            await leaving
        assert not staying.done(), "Keep the shared sync running."
        release.set()
        outcome = await staying
        assert outcome.freshness == "refreshed", "Deliver the shared result."
        assert runner.await_count == 1, "Read upstream once."
    finally:
        await cache.close()


@pytest.mark.asyncio
async def test_close_interrupts_each_waiting_request(tmp_path: pathlib.Path) -> None:
    """A stopped sync must not look like a cancelled request."""
    flights = SyncFlights(RemoteCacheStore(tmp_path))
    _, waiters = await _two_waiters(flights, asyncio.Event())
    await flights.close()
    results = await asyncio.gather(*waiters, return_exceptions=True)
    assert [type(result) for result in results] == [InterruptedError] * 2, (
        "Let each request go on without its sync."
    )


@pytest.mark.parametrize(
    ("kind", "is_forced", "counted"),
    [
        ("lody_machines", False, {"studio.catalogues": 1}),
        ("github_repositories", False, {"studio.repositories": 1}),
        ("lody_machines", True, {}),
        ("github_issues_list", False, {}),
    ],
)
@pytest.mark.asyncio
async def test_a_fresh_snapshot_counts_as_reuse(
    tmp_path: pathlib.Path, *, kind: str, is_forced: bool, counted: dict[str, int]
) -> None:
    """Count what Lody was spared, but not a forced or unrelated read."""
    cache = RemoteCacheStore(tmp_path)
    await cache.initialize()
    pending = collections.Counter[str]()
    try:
        async with cache.engine.begin() as conn:
            now, later = cache.clock.now_iso(), cache.clock.after_iso(60)
            await put_watermark(conn, SyncWatermark(kind, "ws-1", now, later, "ok"))
        with REUSED.set(pending):
            await SyncFlights(cache).reuse((kind, "ws-1"), force=is_forced)
    finally:
        await cache.close()
    assert pending == counted, "Name the operation that did not run."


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
