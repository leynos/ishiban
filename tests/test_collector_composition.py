"""Start workspace companions through the CLI's own composition."""

import asyncio
import contextlib
import dataclasses as dc
import functools
import typing as typ
from unittest import mock

import cyclopts
import pytest
import sqlalchemy as sa
from studio_support import stub_lody_catalogues, studio_transport
from test_source_supervision import _event, _Pacing, _Source

from ishiban import cli, collector_log, collector_roadmaps
from ishiban.collector import Collector
from ishiban.collector_roadmaps import RoadmapAccess, roadmap_worker
from ishiban.collector_wiring import CollectorOptions, collector_lock
from ishiban.event_log import LogQuery, LogUnavailableError
from ishiban.github_branch_prs import BranchPullRequests
from ishiban.lody_admission import DeferredError
from ishiban.observation import CataloguePage
from ishiban.storage import Store
from ishiban.storage.remote_cache import RemoteCacheStore
from ishiban.storage.remote_cache_roadmaps import SharedPublications
from ishiban.task_ownership import cancel_and_reap
from ishiban.worktree_upstreams import WorktreeUpstreams
from tests.studio_roadmap_support import link_repository

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib
    import types

    from cmd_mox import CmdMox


def _workers(module: types.ModuleType = collector_roadmaps) -> int:
    """Count one module's live workers by the coroutine that each task runs.

    Returns
    -------
    int
        Workers on the current loop.
    """
    code = module._run.__code__
    return sum(
        getattr(task.get_coro(), "cr_code", None) is code
        for task in asyncio.all_tasks()
    )


async def _until(condition: cabc.Callable[[], bool]) -> None:
    """Wait for a condition within the test's own time limit."""
    async with asyncio.timeout(10):
        while True:
            if condition():
                return
            await asyncio.sleep(0.01)


async def _wait_published(cache_directory: pathlib.Path, expected: list[str]) -> None:
    """Poll the shared cache until another process could read the documents."""
    async with asyncio.timeout(10):
        while True:
            if await _published(cache_directory) == expected:
                return
            await asyncio.sleep(0.01)


async def _published(cache_directory: pathlib.Path) -> list[str]:
    """Read published roadmaps through a second, independent connection.

    Returns
    -------
    list[str]
        Repository names, without calling any Studio read.
    """
    reader = RemoteCacheStore(cache_directory)
    await reader.initialize()
    try:
        async with reader.engine.connect() as conn:
            # Retirement writes a row before the blob and directory reads finish.
            rows = await conn.execute(
                sa.text(
                    "SELECT repository FROM roadmap_exports "
                    "WHERE file_path IS NOT NULL AND documents_json IS NOT NULL"
                )
            )
            return [str(name) for name in rows.scalars()]
    finally:
        await reader.close()


@pytest.mark.asyncio
async def test_retirement_is_not_a_publication(tmp_path: pathlib.Path) -> None:
    """A commit change retires the old row before the new listing arrives."""
    cache = RemoteCacheStore(tmp_path)
    await cache.initialize()
    try:
        await link_repository(cache)
        await SharedPublications(cache, "2026-12-15T10:00:00Z").forget("a/b")
        assert await _published(tmp_path) == [], "Wait for the document itself."
    finally:
        await cache.close()


@pytest.mark.asyncio
async def test_one_worker_publishes_and_survives_reconnects(
    tmp_path: pathlib.Path, cmd_mox: CmdMox
) -> None:
    """Collection starts with the workspace, not with an API read or an observer."""
    stub_lody_catalogues(cmd_mox)
    cmd_mox.stub("mapsplice").returns(stdout='{"format_version":2,"phases":[]}')
    calls: list[str] = []
    transport = studio_transport(calls=calls)
    state, cache = tmp_path / "state", tmp_path / "cache"
    source, pacing = _Source("ws-1"), _Pacing()
    access = RoadmapAccess(transport, cache)
    options = CollectorOptions(
        source_ports=source.ports(),
        github=False,
        sleep=pacing.sleep,
        companions=(functools.partial(roadmap_worker, access),),
    )
    state.mkdir()
    running = asyncio.create_task(
        cli.collect_workspace(state, "leynos", options, workspace_id="ws-1")
    )
    try:
        await _until(lambda: source.attempts == 1)
        await _wait_published(cache, ["leynos/ishiban"])
        assert calls.count("/graphql") == 3, "Check the head, blob and directory once."
        reads = len(calls)
        pacing.reconnect.set()
        source.queue.put_nowait(None)
        await _until(lambda: source.attempts >= 2)
        assert _workers() == 1, "A reconnect must not start a second worker."
        assert len(calls) == reads, "A reconnect must not repeat discovery."
    finally:
        await cancel_and_reap([running])
    assert _workers() == 0, "Reap the worker with its workspace."
    with collector_lock(state):
        assert await transport.list_installations(), "Leave the lent client open."
    await transport.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("has_github", [True, False])
async def test_collect_binds_the_worker_to_the_selected_directories(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, *, has_github: bool
) -> None:
    """The command shares the API's cache, and ``--no-github`` starts no worker."""
    page = CataloguePage(workspace_id="ws-1", sessions=[])
    monkeypatch.setattr(cli.LodySource, "discover", mock.AsyncMock(return_value=page))
    alive: list[int] = []
    close = mock.AsyncMock(side_effect=lambda: alive.append(_workers()))
    transport = mock.AsyncMock(close=close)
    build = mock.Mock(return_value=transport)
    monkeypatch.setattr(cli, "build_collector_github_transport", build)
    services = mock.Mock()
    services.return_value.close = mock.AsyncMock()
    monkeypatch.setattr(collector_roadmaps, "StudioService", services)
    monkeypatch.setattr(collector_roadmaps, "collect_pass", mock.AsyncMock())
    monkeypatch.setenv("LODY_DATA_DIR", str(tmp_path / "lody"))
    observed: list[int] = []

    async def run(worker: Collector, _catalogue: CataloguePage) -> None:
        """Let any companion start, then record how many are running."""
        await asyncio.sleep(0)
        expected = (
            (WorktreeUpstreams(tmp_path / "lody"), BranchPullRequests(transport))
            if has_github
            else None
        )
        assert worker.enrichment.inferred.sources == expected, (
            "Without GitHub, infer nothing new."
        )
        observed.append(_workers())

    monkeypatch.setattr(Collector, "run", run)
    await cli.collect(
        directories=cli.CommandDirectories(
            state_directory=tmp_path / "state",
            config_directory=tmp_path / "config",
            cache_directory=tmp_path / "cache",
        ),
        github=has_github,
    )
    assert observed == [int(has_github)], "GitHub alone decides roadmap collection."
    assert services.call_count == int(has_github), "Bind at most one Studio service."
    if has_github:
        config = services.call_args.args[0]
        assert (config.workspace_id, config.workspace_slug) == ("ws-1", "leynos"), (
            "Discover the public workspace through its selector."
        )
        assert config.cache_directory == tmp_path / "cache", "Share the API's cache."
        assert build.call_args.args == (tmp_path / "config",), (
            "Build the client from the selected settings."
        )
        assert config.borrowed_transport is transport, "Share the installation client."
        services.return_value.close.assert_awaited_once()
        assert alive == [0], "Reap the worker before closing its client."


@contextlib.asynccontextmanager
async def _second_reader(state: pathlib.Path) -> cabc.AsyncIterator[Store]:
    """Open the collector's journal as the API process does.

    Yields
    ------
    Store
        An independent connection that performs no migration.
    """
    store = Store(cli.database_url(state), "ws-1")
    await store.initialize(migrate=False)
    try:
        yield store
    finally:
        await store.close()


async def _wait_indexed(state: pathlib.Path, kind: str, detail: str = "") -> list[str]:
    """Poll the index through a separate store, as the API process would.

    Returns
    -------
    list[str]
        Event kinds, newest first, once an entry of ``kind`` whose detail
        contains ``detail`` has been indexed.
    """
    async with _second_reader(state) as reader, asyncio.timeout(10):
        while True:
            try:
                page = await reader.log.reader.page(LogQuery())
            except LogUnavailableError:
                pass
            else:
                if any(e.kind == kind and detail in e.detail for e in page.entries):
                    return [entry.kind for entry in page.entries]
            await asyncio.sleep(0.01)


@pytest.mark.asyncio
async def test_one_indexer_runs_without_github_across_reconnects(
    tmp_path: pathlib.Path,
) -> None:
    """The log fills before any API read and never counts a replayed event twice."""
    source, pacing = _Source("ws-1"), _Pacing()
    options = CollectorOptions(
        source_ports=source.ports(), github=False, sleep=pacing.sleep
    )
    running = asyncio.create_task(
        cli.collect_workspace(tmp_path, "leynos", options, workspace_id="ws-1")
    )
    try:
        await _until(lambda: source.attempts == 1)
        source.queue.put_nowait(_event("ws-1", 2))
        first = await _wait_indexed(tmp_path, "send")
        pacing.reconnect.set()
        source.queue.put_nowait(None)
        await _until(lambda: source.attempts >= 2)
        assert _workers(collector_log) == 1, "A reconnect must keep the one indexer."
        assert _workers() == 0, "Roadmap collection needs GitHub."
        source.queue.put_nowait(_event("ws-1", 2))
        third = _event("ws-1", 3)
        latest = dc.replace(
            third, event=dc.replace(third.event, user_turn_id="next-turn")
        )
        source.queue.put_nowait(latest)
        kinds = await _wait_indexed(tmp_path, "send", "Turn started · next-turn")
        assert first.count("send") == 1, "The first turn was logged once."
        assert kinds.count("send") == 2, "Index the new turn but not the replay."
    finally:
        await cancel_and_reap([running])
    assert _workers(collector_log) == 0, "Reap the indexer with its workspace."
    with collector_lock(tmp_path):
        assert await _wait_indexed(tmp_path, "send") == kinds, "The log outlives it."


@pytest.mark.asyncio
async def test_a_broken_index_never_stops_observation(tmp_path: pathlib.Path) -> None:
    """The journal keeps advancing while the disposable index cannot be read."""
    broken = tmp_path / "observatory.sqlite3.log.sqlite3"
    broken.write_bytes(b"not a database" * 100)
    source, pacing = _Source("ws-1"), _Pacing()
    options = CollectorOptions(
        source_ports=source.ports(), github=False, sleep=pacing.sleep
    )
    with mock.patch.object(collector_log, "_LOGGER") as logger:
        running = asyncio.create_task(
            cli.collect_workspace(tmp_path, "leynos", options, workspace_id="ws-1")
        )
        try:
            await _until(lambda: source.attempts == 1 and logger.warning.called)
            source.queue.put_nowait(_event("ws-1", 2))
            async with asyncio.timeout(10):
                await source.accepted.wait()
            assert not running.done(), "Observation outlives an index failure."
            assert _workers(collector_log) == 1, "Keep retrying the index."
        finally:
            await cancel_and_reap([running])
    async with _second_reader(tmp_path) as reader:
        events = await reader.events(0)
    assert "turn.started" in {event["eventType"] for event in events}, (
        "The journal must hold the event observed during the failure."
    )


@pytest.mark.parametrize(
    ("wait", "ending"),
    [
        (200.4, "observe the workspace. If not, try again in 201 seconds."),
        (None, "observe the workspace."),
    ],
)
@pytest.mark.asyncio
async def test_a_deferred_first_start_explains_itself(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    wait: float | None,
    ending: str,
) -> None:
    """Give the cause, and a delay only when waiting is known to help."""
    refuse = mock.AsyncMock(side_effect=DeferredError("Recently checked.", wait))
    monkeypatch.setattr(cli.LodySource, "discover", refuse)
    with pytest.raises(cyclopts.ValidationError) as refused:
        await cli.collect(
            directories=cli.CommandDirectories(state_directory=tmp_path / "state"),
            github=False,
        )
    message = str(refused.value)
    assert "Recently checked. Another collector may already" in message, (
        "Name the known cause and the likely one."
    )
    assert message.rstrip().endswith(ending), "Promise nothing without an estimate."
