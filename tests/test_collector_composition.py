"""Start workspace companions through the CLI's own composition."""

import asyncio
import functools
import typing as typ
from unittest import mock

import pytest
import sqlalchemy as sa
from studio_support import stub_lody_catalogues, studio_transport
from test_source_supervision import _Pacing, _Source

from ishiban import cli, collector_roadmaps
from ishiban.collector import Collector
from ishiban.collector_roadmaps import RoadmapAccess, roadmap_worker
from ishiban.collector_wiring import CollectorOptions, collector_lock
from ishiban.observation import CataloguePage
from ishiban.storage.remote_cache import RemoteCacheStore
from ishiban.task_ownership import cancel_and_reap

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from cmd_mox import CmdMox


def _workers() -> int:
    """Count live roadmap workers by the coroutine that each task runs.

    Returns
    -------
    int
        Workers on the current loop.
    """
    code = collector_roadmaps._run.__code__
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
            rows = await conn.execute(sa.text("SELECT repository FROM roadmap_exports"))
            return [str(name) for name in rows.scalars()]
    finally:
        await reader.close()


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
        await _until(lambda: calls.count("/graphql") >= 2 and source.attempts == 1)
        await _wait_published(cache, ["leynos/ishiban"])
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
    observed: list[int] = []

    async def run(_worker: Collector, _catalogue: CataloguePage) -> None:
        """Let any companion start, then record how many are running."""
        await asyncio.sleep(0)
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
