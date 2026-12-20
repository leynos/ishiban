"""Exercise independent source lifetimes with the real workspace journal."""

import asyncio
import contextlib
import dataclasses as dc
import typing as typ
from unittest import mock

import msgspec
import pytest
from storage_support import opened_store
from test_storage_catalogue import entry

from ishiban import cli, observation
from ishiban.collector import Collector, CollectorOptions
from ishiban.collector_wiring import collector_lock
from ishiban.observation_journal import SupersededGenerationError
from ishiban.session_registry import ExternalSessionRef
from ishiban.source_supervision import MAX_REFRESHES, AdditionalSource
from ishiban.storage.source_fence import SourceRejection, SourceRejections
from ishiban.task_ownership import cancel_and_reap
from ishiban.workspace_state import WorkspaceConfig

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

    from ishiban.source_supervision import Checkpoint
    from ishiban.storage import Store


@dc.dataclass(slots=True)
class _Source:
    """Drive one observer independently of its sibling or any CLI."""

    workspace: str
    queue: asyncio.Queue[
        observation.Observation | observation.SourceDiagnostic | None
    ] = dc.field(default_factory=asyncio.Queue)
    attempts: int = 0
    closed: int = 0
    unavailable: bool = False
    checkpoint: Checkpoint | None = None
    positions: list[int | None] = dc.field(default_factory=list)
    accepted: asyncio.Event = dc.field(default_factory=asyncio.Event)
    gate: asyncio.Event | None = None
    entered: asyncio.Event = dc.field(default_factory=asyncio.Event)

    def ports(self, checkpoint: Checkpoint | None = None) -> observation.SourcePorts:
        """Register the source-specific resume callback.

        Returns
        -------
        observation.SourcePorts
            One bounded catalogue and cancellable stream.
        """
        self.checkpoint = checkpoint
        return observation.SourcePorts(self, self.observe)

    async def discover(self) -> observation.CataloguePage:
        """Discover an identical raw child and parent in every workspace.

        Returns
        -------
        observation.CataloguePage
            A complete source page with an absent parent.
        """
        self.entered.set()
        if self.gate is not None:
            await self.gate.wait()
        session = observation.DiscoveredSession(
            id="child", parent_session_id="root", title=self.workspace
        )
        return observation.CataloguePage(
            workspace_id=self.workspace, sessions=[session]
        )

    @contextlib.asynccontextmanager
    async def observe(
        self, workspace_id: str
    ) -> cabc.AsyncIterator[
        cabc.AsyncIterator[observation.Observation | observation.SourceDiagnostic]
    ]:
        """Validate scope and count every completed stream lifetime.

        Yields
        ------
        AsyncIterator
            A controllable stream of provider facts.

        Raises
        ------
        OSError
            If the source cannot attach at startup.
        """
        assert self.workspace == workspace_id, (
            "Never attach with the public workspace by mistake."
        )
        self.attempts += 1
        if self.unavailable:
            raise OSError
        if self.checkpoint:
            self.positions.append(await self.checkpoint("stream"))
        try:
            async with contextlib.aclosing(self._events()) as events:
                yield events
        finally:
            self.closed += 1

    async def _events(
        self,
    ) -> cabc.AsyncGenerator[observation.Observation | observation.SourceDiagnostic]:
        """Deliver readiness, then wait for the test to disconnect this source.

        Yields
        ------
        observation.Observation or observation.SourceDiagnostic
            The same stream identity on every reconnection.
        """
        yield _event(self.workspace, 1)
        while (record := await self.queue.get()) is not None:
            yield record
            self.accepted.set()


def _event(workspace: str, sequence: int) -> observation.Observation:
    """Construct a source event with a stable replay identity.

    Returns
    -------
    observation.Observation
        Readiness or a named turn on the same external child.
    """
    return observation.Observation(
        observation.LifecycleEvent(
            workspace_id=workspace,
            observed_at=sequence,
            stream_id="stream",
            sequence=sequence,
            type="ready" if sequence == 1 else "turn.started",
            session_id=None if sequence == 1 else "child",
            user_turn_id=None if sequence == 1 else "turn",
        )
    )


async def _wait(store: Store, primary: str, secondary: str) -> dict[str, object]:
    """Wait for both current phases without relying on scheduling order.

    Returns
    -------
    dict[str, object]
        The committed secondary phase.
    """
    async with asyncio.timeout(5):
        while True:
            health = typ.cast(
                "dict[str, object]", (await store.snapshot())["collector"]
            )
            peers = typ.cast("list[dict[str, object]]", health.get("sources", []))
            if peers and (health["state"], peers[0]["state"]) == (primary, secondary):
                return peers[0]
            await asyncio.sleep(0.01)


@dc.dataclass(slots=True)
class _Pacing:
    """Separate periodic refresh sleeps from the controllable reconnect wait."""

    reconnect: asyncio.Event = dc.field(default_factory=asyncio.Event)

    async def sleep(self, delay: float) -> None:
        """Block after a failure until the test permits a new generation."""
        if delay == 300:
            await asyncio.Event().wait()
        else:
            await self.reconnect.wait()


def _start(
    store: Store, primary: _Source, peer: _Source, pacing: _Pacing
) -> asyncio.Task[None]:
    """Run a configured collector without the native subprocess readers.

    Returns
    -------
    asyncio.Task
        The one task whose cancellation owns both observers.
    """
    options = CollectorOptions(
        source_ports=primary.ports(),
        github=False,
        sleep=pacing.sleep,
        additional_sources=(AdditionalSource("local", peer.workspace, peer.ports),),
    )
    return asyncio.create_task(
        Collector.primary(store, "selector", options=options).run()
    )


@pytest.mark.asyncio
async def test_sibling_progress_recovery_and_cleanup(tmp_path: Path) -> None:
    """One refusal leaves the other observer and checkpoint untouched."""
    baseline = asyncio.all_tasks()
    primary, peer, pacing = _Source("w1"), _Source("remote"), _Pacing()
    async with opened_store(tmp_path) as store:
        task = _start(store, primary, peer, pacing)
        try:
            await _wait(store, "following", "following")
            peer.queue.put_nowait(observation.SourceDiagnostic("refused"))
            peer.queue.put_nowait(None)
            failed = await _wait(store, "following", "disconnected")
            assert "refused" in str(failed["lastError"]), "Keep the refusal headline."
            primary.queue.put_nowait(_event("w1", 2))
            await asyncio.wait_for(primary.accepted.wait(), timeout=5)
            assert await store.journal("lody-default").checkpoint("stream") == 2, (
                "Keep independent progress."
            )
            pacing.reconnect.set()
            recovered = await _wait(store, "following", "following")
            assert recovered["generation"] == 2, (
                "Only the failed peer should reconnect."
            )
            assert peer.positions == [None, 1], (
                "Resume at the peer's accepted sequence."
            )
            assert primary.attempts == 1, "Never restart a healthy observer."
            await _assert_distinct_families(store)
        finally:
            await cancel_and_reap([task])
    assert not asyncio.all_tasks() - baseline, "Shutdown must reap all source tasks."
    assert primary.closed == 1, "Reap the primary lifetime."
    assert peer.closed == 2, "Reap both secondary lifetimes."
    async with opened_store(tmp_path) as reopened:
        await _wait(reopened, "stopped", "stopped")


async def _assert_distinct_families(store: Store) -> None:
    """Check ownership and late parent resolution for equal raw IDs."""
    child = await store.registry.bind(ExternalSessionRef("local", "remote", "child"))
    parent = await store.registry.bind(ExternalSessionRef("local", "remote", "root"))
    remote = await store.session_projection(child.session_id)
    legacy = await store.session_projection("child")
    assert remote, "Keep the remote projection during a refusal."
    assert legacy, "Keep the primary projection during a refusal."
    assert remote["parentSessionId"] == parent.session_id, "Keep the remote family."
    assert legacy["parentSessionId"] == "root", "Retain the original parent ID."
    assert remote["title"] == "remote", "Remote catalogue metadata must survive."


@pytest.mark.asyncio
async def test_primary_outage_does_not_delay_secondary_startup(tmp_path: Path) -> None:
    """The secondary can publish even when the first attach immediately fails."""
    primary = _Source("w1", unavailable=True)
    peer = _Source("remote")
    async with opened_store(tmp_path) as store:
        task = _start(store, primary, peer, _Pacing())
        try:
            await _wait(store, "disconnected", "following")
            assert peer.positions == [None], "A failed primary cannot block startup."
            assert await store.session_projection("child") is None, (
                "Do not fabricate a primary child."
            )
        finally:
            await cancel_and_reap([task])
    assert peer.closed == 1, "A disconnected primary must not leak its sibling."


@pytest.mark.asyncio
async def test_stale_catalogue_and_health_are_fenced(tmp_path: Path) -> None:
    """Only the current generation can allocate IDs or publish source health."""
    reports: list[SourceRejection] = []
    async with opened_store(tmp_path) as store:
        source = store.journal(
            "local",
            upstream_workspace="remote",
            rejections=SourceRejections(reports.append),
        )
        old = await source.begin_generation()
        page = await _Source("remote").discover()
        mapped = await source.reserve_catalogue_identities(page, old)
        public = mapped.sessions[0].id
        assert await store.registry.owner(public) == ExternalSessionRef(
            "local", "remote", page.sessions[0].id
        ), "Reserve the public identity before publishing catalogue facts."
        candidate = msgspec.structs.replace(entry(), session_id=public)
        current = await source.begin_generation()
        before = await store.snapshot()
        with pytest.raises(SupersededGenerationError):
            await source.catalogue(candidate, old)
        with pytest.raises(SupersededGenerationError):
            await source.health("following", old)
        with pytest.raises(SupersededGenerationError):
            await source.reserve_catalogue_identities(page, old)
        with pytest.raises(
            ValueError, match="Catalogue identity belongs to another source"
        ):
            await source.catalogue(entry(), current)
        assert await store.snapshot() == before, "No stale or foreign writes."
        assert [(r.operation, r.reason, r.rejected) for r in reports] == [
            ("publish", "stale_generation", count) for count in (1, 2, 3)
        ], "Report each fenced command once, without counting unrelated failures."
        await source.catalogue(candidate, current)
        assert await store.session_projection(candidate.session_id), (
            "Accept the current source."
        )


@pytest.mark.parametrize("names", [("lody-default",), ("a", "a"), ("a", "b", "c", "d")])
def test_reject_competing_or_unbounded_observers(names: tuple[str, ...]) -> None:
    """Reserve a stream slot per instance and prevent competing generations."""
    sources = tuple(
        AdditionalSource(name, "remote", _Source("remote").ports) for name in names
    )
    with pytest.raises(ValueError, match="distinct"):
        Collector.primary(
            mock.Mock(),
            "workspace",
            options=CollectorOptions(additional_sources=sources),
        )


async def _wait_for_admission(workers: list[_Source]) -> int:
    """Wait until every observer has tried to enter the shared budget.

    Returns
    -------
    int
        The number admitted while the test holds the gate closed.
    """
    while True:
        count = sum(source.entered.is_set() for source in workers)
        if count >= MAX_REFRESHES and all(w.attempts for w in workers):
            return count
        await asyncio.sleep(0.01)


@pytest.mark.asyncio
async def test_catalogue_slots_are_global_and_release_to_waiters(
    tmp_path: Path,
) -> None:
    """Three ready sources share two refresh slots without starving the last."""
    gate = asyncio.Event()
    workers = [_Source(workspace, gate=gate) for workspace in ("w1", "a", "b")]
    peers = tuple(
        AdditionalSource(w.workspace, w.workspace, w.ports) for w in workers[1:]
    )
    options = CollectorOptions(
        github=False, source_ports=workers[0].ports(), additional_sources=peers
    )
    async with opened_store(tmp_path) as store:
        collector = Collector.primary(store, "selector", options=options)
        task = asyncio.create_task(collector.run())
        try:
            async with asyncio.timeout(5):
                count = await _wait_for_admission(workers)
                assert count == MAX_REFRESHES, "One refresh must queue."
                gate.set()
                await asyncio.gather(*(w.entered.wait() for w in workers))
        finally:
            await cancel_and_reap([task])
        assert all(w.closed == 1 for w in workers), "Reap every stream."


@pytest.mark.asyncio
async def test_saved_workspace_can_start_without_primary_discovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A saved identity lets a local source start under the normal process lock."""
    marker = tmp_path / "workspace.json"
    marker.write_bytes(msgspec.json.encode(WorkspaceConfig("w1", "selector")))
    primary = _Source("w1", unavailable=True)
    peer = _Source("remote")
    discover = mock.AsyncMock(
        side_effect=AssertionError("Unexpected primary discovery")
    )
    monkeypatch.setattr(cli.LodySource, "discover", discover)
    options = CollectorOptions(
        source_ports=primary.ports(),
        github=False,
        sleep=_Pacing().sleep,
        additional_sources=(AdditionalSource("local", peer.workspace, peer.ports),),
    )
    running = asyncio.create_task(cli.collect_workspace(tmp_path, "selector", options))
    try:
        await asyncio.wait_for(peer.entered.wait(), timeout=5)
        with pytest.raises(BlockingIOError), collector_lock(tmp_path):
            pytest.fail("A second collector must not acquire the workspace.")
        discover.assert_not_awaited()
    finally:
        await cancel_and_reap([running])
    assert peer.closed == 1, "Close the local source before releasing the lock."
