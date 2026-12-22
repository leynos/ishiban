"""Rehearse a provider change through the CLI's own composition.

The collector always treats the original Lody source as primary. Changing the
default therefore means that new work arrives from another source. This test
starts with one hosted session, moves new work to a second provider that reuses
the same upstream ID, loses the hosted source, and restarts. Neither provider
creates or changes an upstream session.
"""

import asyncio
import contextlib
import functools
import typing as typ
from unittest import mock

import pytest
from falcon import testing
from session_history_support import request_history
from storage_support import as_snapshot
from studio_support import stub_lody_catalogues, studio_transport
from test_collector_composition import (
    _published,
    _second_reader,
    _until,
    _wait_indexed,
    _wait_published,
    _workers,
)
from test_source_supervision import _event, _Pacing, _Source, _wait

from ishiban import cli, collector_log
from ishiban.api import create_app
from ishiban.api_readers import ApiReaders
from ishiban.collector_roadmaps import RoadmapAccess, roadmap_worker
from ishiban.collector_wiring import CollectorOptions
from ishiban.lody_history import LodyHistoryReader
from ishiban.session_reads import ReadCapabilities
from ishiban.session_registry import LEGACY_PROVIDER, ExternalSessionRef
from ishiban.source_supervision import AdditionalSource, SourceSupervision
from ishiban.task_ownership import cancel_and_reap

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from cmd_mox import CmdMox

    from ishiban.github_app_transport import GitHubAppTransport
    from ishiban.storage import Store

_HOSTED = ExternalSessionRef(LEGACY_PROVIDER, "ws-1", "child")
_PEER = ExternalSessionRef("simulated", "remote-workspace", "child")


@contextlib.asynccontextmanager
async def _collecting(
    root: pathlib.Path,
    transport: GitHubAppTransport,
    hosted: _Source,
    peer: _Source | None = None,
) -> cabc.AsyncIterator[_Pacing]:
    """Run one collector process with both workspace workers.

    Yields
    ------
    _Pacing
        Releases any source waiting to reconnect.
    """
    pacing = _Pacing()
    sources = (
        ()
        if peer is None
        else (
            AdditionalSource(
                _PEER.provider_instance, _PEER.upstream_workspace, peer.ports
            ),
        )
    )
    access = RoadmapAccess(transport, root / "cache", root / "config")
    options = CollectorOptions(
        source_ports=hosted.ports(),
        github=False,
        sleep=pacing.sleep,
        supervision=SourceSupervision(additional_sources=sources),
        companions=(functools.partial(roadmap_worker, access),),
    )
    running = asyncio.create_task(
        cli.collect_workspace(root / "state", "leynos", options, workspace_id="ws-1")
    )
    try:
        await _until(lambda: _counts() == (1, 1) or running.done())
        assert not running.done(), "Collection must stay live."
        yield pacing
        assert _counts() == (1, 1), "Keep one roadmap and one log worker."
    finally:
        await cancel_and_reap([running])
    assert _counts() == (0, 0), "Reap both workers with the workspace."


def _counts() -> tuple[int, int]:
    """Count live roadmap and log workers.

    Returns
    -------
    tuple[int, int]
        One of each while a workspace is collected.
    """
    return _workers(), _workers(collector_log)


async def _owners(store: Store) -> dict[ExternalSessionRef, str]:
    """Map each upstream owner to its public ID on the visible board.

    Returns
    -------
    dict[ExternalSessionRef, str]
        One entry per visible session.
    """
    owners = {}
    board = await store.snapshot()
    assert board["workspaceId"] == "ws-1", "Never publish an upstream workspace."
    for row in as_snapshot(board)["sessions"]:
        owner = await store.registry.owner(row["sessionId"])
        assert owner is not None, "Every visible session keeps a registered owner."
        owners[owner] = row["sessionId"]
    return owners


async def _wait_owned(store: Store, count: int) -> dict[ExternalSessionRef, str]:
    """Wait until the board shows the expected number of sessions.

    Returns
    -------
    dict[ExternalSessionRef, str]
        Public IDs by owner.
    """
    async with asyncio.timeout(10):
        while True:
            owners = await _owners(store)
            if len(owners) == count:
                return owners
            await asyncio.sleep(0.01)


async def _send(source: _Source, sequence: int) -> None:
    """Deliver one observation and wait until its transaction has finished."""
    source.accepted.clear()
    source.queue.put_nowait(_event(source.workspace, sequence))
    await asyncio.wait_for(source.accepted.wait(), timeout=5)


async def _refuse_history(store: Store, public: str) -> None:
    """Report the peer's unsupported history without trying the hosted reader."""
    key = (_PEER.provider_instance, _PEER.upstream_workspace)
    sources = ApiReaders(providers={key: ReadCapabilities()})
    async with testing.ASGIConductor(create_app(store, sources=sources)) as api:
        result = await request_history(api, store, public)
    assert result.status_code == 501, "Report an unsupported read as such."
    assert _PEER.upstream_workspace not in result.text, "Hide the upstream workspace."


@pytest.mark.asyncio
async def test_sessions_and_workers_survive_a_provider_change(
    tmp_path: pathlib.Path, cmd_mox: CmdMox, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both owners stay visible through a change, an outage and a restart."""
    stub_lody_catalogues(cmd_mox)
    cmd_mox.stub("mapsplice").returns(stdout='{"format_version":2,"phases":[]}')
    fallback = mock.AsyncMock()
    monkeypatch.setattr(LodyHistoryReader, "read", fallback)
    transport = studio_transport(calls=[])
    state = tmp_path / "state"
    state.mkdir()
    async with contextlib.AsyncExitStack() as stack:
        stack.push_async_callback(transport.close)
        async with (
            _collecting(tmp_path, transport, _Source("ws-1")),
            _second_reader(state) as store,
        ):
            assert await _wait_owned(store, 1) == {_HOSTED: "child"}, (
                "Start with the hosted session under its original ID."
            )
            await _wait_published(tmp_path / "cache", ["leynos/ishiban"])

        peer = _Source(_PEER.upstream_workspace)
        hosted = _Source("ws-1")
        async with (
            _collecting(tmp_path, transport, hosted, peer) as pacing,
            _second_reader(state) as store,
        ):
            await _wait(store, "following", "following")
            owners = await _wait_owned(store, 2)
            assert owners[_HOSTED] == "child", "The old session keeps its owner."
            assert owners[_PEER] != "child", "Never merge a shared upstream ID."
            await _send(peer, 2)
            await _wait_indexed(state, "send")
            hosted.unavailable = True
            hosted.queue.put_nowait(None)
            pacing.reconnect.set()
            await _wait(store, "disconnected", "following")
            await _send(peer, 3)
            assert await _owners(store) == owners, "An outage hides no session."
            await _refuse_history(store, owners[_PEER])

        peer = _Source(_PEER.upstream_workspace)
        async with (
            _collecting(tmp_path, transport, _Source("ws-1"), peer),
            _second_reader(state) as store,
        ):
            await _wait(store, "following", "following")
            assert await _owners(store) == owners, "A restart preserves both owners."
            assert peer.positions == [3], "Resume the peer from its own position."
            before = await store.current_cursor()
            await _send(peer, 3)
            assert await store.current_cursor() == before, (
                "A duplicate must not advance the journal."
            )
            await _send(peer, 4)
            assert await store.current_cursor() > before, "New work still arrives."
        assert await _published(tmp_path / "cache") == ["leynos/ishiban"], (
            "Keep one publication for the workspace."
        )
    fallback.assert_not_awaited()
