"""Prove that agent labels come from local evidence before Lody (#211)."""

import asyncio
import dataclasses as dc
import functools
import typing as typ
from unittest import mock

import httpx2
import pytest
import pytest_asyncio
import sqlalchemy as sa

from ishiban import agent_evidence, session_agent
from ishiban.agent_evidence import LocalAgentEvidence
from ishiban.api import create_app
from ishiban.api_routes import AppConfig
from ishiban.domain import CatalogueEntry, StorageUnavailableError
from ishiban.lody_budget import Lane
from ishiban.session_agent import AgentDetails, AgentSources, SessionAgentDetails
from ishiban.storage.remote_cache_lody import replace_lody_catalogues
from ishiban.storage.session_queries import session_queries
from ishiban.studio_config import StudioServiceConfig
from ishiban.studio_lody_rows import CachedAgentConfigRow, LodyCatalogueBatch
from ishiban.studio_service import StudioService
from tests.catalogue_refresh_support import RefreshRig
from tests.lody_process_support import create_fake_lody
from tests.loopback_support import served
from tests.mcp_support import client_at
from tests.storage_support import opened_store

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from ishiban.storage.store import Store

_ANSWER = """
import json
if args[0] == 'session':
    payload = json.dumps({'ok': True, 'workspace': {'id': 'w1'},
        'latestHistoryAt': None, 'session': {'id': args[-1],
        'agentType': 'codex', 'agentConfigId': 'c1'}})
else:
    payload = json.dumps({'ok': True, 'workspaceId': 'w1', 'agentConfig':
        {'id': args[2], 'name': 'Online ' + args[2], 'agentType': 'codex'}})
"""


class _Rig:
    """Serve one journal and one Studio cache to a reader with a fake CLI."""

    def __init__(self, directory: pathlib.Path, store: Store) -> None:
        """Write the executable without opening the cache."""
        self.store = store
        executable, self._calls = create_fake_lody(directory / "cli", _ANSWER)
        self.executable = str(executable)
        self.studio = StudioService(
            StudioServiceConfig(
                workspace_id="w1",
                workspace_slug="leynos",
                cache_directory=directory / "cache",
            )
        )

    def reader(self) -> SessionAgentDetails:
        """Compose a reader as a new process would, over the same files.

        Returns
        -------
        SessionAgentDetails
            Reader with empty caches of its own.
        """
        evidence = LocalAgentEvidence(session_queries(self.store), self.studio)
        return SessionAgentDetails(
            "w1", "leynos", self.executable, AgentSources(evidence=evidence)
        )

    @property
    def started(self) -> list[str]:
        """Commands that ran, in order.

        Returns
        -------
        list of str
            For example, ``agent-config c1``.
        """
        if not self._calls.exists():
            return []
        lines = self._calls.read_text(encoding="utf-8").splitlines()
        return [
            f"{args[0]} {args[2] if args[0] == 'agent-config' else args[-1]}"
            for args in (line.split("\t") for line in lines)
        ]

    async def assign(self, session: str, config: str | None) -> None:
        """Observe a catalogue row, as the collector does."""
        generation = await self.store.begin_generation()
        await self.store.catalogue(
            CatalogueEntry(
                session_id=session,
                machine_id="m1",
                title="Task",
                archived=False,
                repo_full_name=None,
                branch_name=None,
                pull_requests=[],
                stage="Unknown",
                stage_reason="No evidence",
                agent_config_id=config,
            ),
            generation,
        )

    async def cache(self, name: str, *, age: int = 0, workspace: str = "w1") -> None:
        """Publish a Studio snapshot that names configuration c1."""
        await self.studio.initialize()
        row = CachedAgentConfigRow("c1", name, "m1", "codex", "codex", {}, {}, None)
        stamp = self.studio.cache.clock.after_iso(-age)
        batch = LodyCatalogueBatch((), (row,), (), (), ())
        await replace_lody_catalogues(self.studio.cache, workspace, batch, stamp)


@pytest_asyncio.fixture
async def rig(tmp_path: pathlib.Path) -> cabc.AsyncIterator[_Rig]:
    """Provide an observed session that uses configuration c1.

    Yields
    ------
    _Rig
        Journal, cache and command log.
    """
    state = tmp_path / "state"
    state.mkdir()
    async with opened_store(state) as store:
        live = _Rig(tmp_path, store)
        await live.assign("s1", "c1")
        try:
            yield live
        finally:
            await live.studio.close()


def _named(name: str | None, agent_type: str | None = "codex") -> AgentDetails:
    """Describe the expected labels for configuration c1.

    Returns
    -------
    AgentDetails
        Labels with the given name.
    """
    return AgentDetails(agent_type, "c1", name)


@pytest.mark.asyncio
async def test_a_warm_cache_needs_no_command(rig: _Rig) -> None:
    """The journal and Studio's cache answer without starting Lody."""
    await rig.cache("Reviewer")
    assert await rig.reader().read("s1") == _named("Reviewer"), "Use the cached name."
    assert not rig.started, "Sufficient local evidence starts nothing."


@pytest.mark.asyncio
async def test_a_cached_name_is_bounded_for_display(rig: _Rig) -> None:
    """Local names obey the same limit as names that Lody returns."""
    limit = session_agent.MAX_CONFIGURATION_NAME_LENGTH
    await rig.cache("n" * (limit + 1))
    assert await rig.reader().read("s1") == _named("n" * limit), "Shorten the name."


@pytest.mark.asyncio
async def test_a_cold_cache_reads_one_name_for_every_session(rig: _Rig) -> None:
    """Sessions that share a configuration share its only command."""
    await rig.assign("s2", "c1")
    reader = rig.reader()
    details = await asyncio.gather(*(reader.read(s) for s in ("s1", "s2", "s1")))
    assert details == [_named("Online c1")] * 3, "Every session gets the name."
    assert rig.started == ["agent-config c1"], "No session read is needed."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("age", "workspace"), [(90_000, "w1"), (0, "other")], ids=["old", "foreign"]
)
async def test_an_unsuitable_snapshot_is_not_used(
    rig: _Rig, age: int, workspace: str
) -> None:
    """Old rows and rows of another workspace cannot name a configuration."""
    await rig.cache("Wrong", age=age, workspace=workspace)
    assert await rig.reader().read("s1") == _named("Online c1"), "Ask Lody instead."


@pytest.mark.asyncio
async def test_a_changed_assignment_takes_effect_at_once(rig: _Rig) -> None:
    """A newer catalogue row replaces the configuration, not only its name."""
    await rig.cache("Reviewer")
    reader = rig.reader()
    await reader.read("s1")
    await rig.assign("s1", "c2")
    changed = await reader.read("s1")
    assert changed == AgentDetails("codex", "c2", "Online c2"), "Follow the journal."
    assert rig.started == ["agent-config c2"], "Read only the name that is missing."


@pytest.mark.asyncio
async def test_a_reconnected_source_reuses_names(rig: _Rig) -> None:
    """A new observer generation does not invalidate configuration names."""
    reader = rig.reader()
    before = await reader.read("s1")
    await rig.assign("s1", "c1")
    after = await reader.read("s1")
    assert (before, after) == (_named("Online c1"),) * 2, "Both reads name it."
    assert rig.started == ["agent-config c1"], "Reconnection reads nothing again."


@pytest.mark.asyncio
async def test_a_session_without_an_assignment_asks_lody(rig: _Rig) -> None:
    """Missing evidence is not evidence that no configuration exists."""
    await rig.assign("s3", None)
    assert await rig.reader().read("s3") == _named("Online c1"), "Confirm it online."
    assert rig.started == ["session s3", "agent-config c1"], "Use both commands."


@pytest.mark.asyncio
async def test_a_dropped_assignment_is_not_kept(rig: _Rig) -> None:
    """A catalogue row without a configuration replaces the one before it."""
    await rig.cache("Reviewer")
    await rig.assign("s1", None)
    assert await rig.reader().read("s1") == _named("Reviewer"), "Name the new one."
    assert rig.started == ["session s1"], "Ask Lody which configuration it uses."


@pytest.mark.asyncio
async def test_a_label_without_a_type_asks_the_session(rig: _Rig) -> None:
    """A cached name does not hide that the agent type is still missing."""
    await rig.cache("Reviewer")
    async with rig.studio.cache.engine.begin() as conn:
        await conn.execute(sa.text("UPDATE lody_agent_configs SET agent_type = ''"))
    assert await rig.reader().read("s1") == _named("Reviewer"), "Complete the labels."
    assert rig.started == ["session s1"], "Only the session can supply the type."


@pytest.mark.asyncio
async def test_an_unreadable_journal_asks_lody(rig: _Rig) -> None:
    """A storage failure is missing evidence, not a failed request."""
    queries = dc.replace(
        session_queries(rig.store),
        projection=mock.AsyncMock(side_effect=StorageUnavailableError("down")),
    )
    sources = AgentSources(evidence=LocalAgentEvidence(queries, rig.studio))
    reader = SessionAgentDetails("w1", "leynos", rig.executable, sources)
    details = await reader.read("s1")
    assert details == _named("Online c1"), "Confirm it online."
    assert rig.started == ["session s1", "agent-config c1"], "Use both commands."


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["lody", "cache"])
async def test_a_deferred_name_resolves_on_a_later_request(
    rig: _Rig, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    """A new request completes the labels once the spacing or the cache allows."""
    budget = RefreshRig(tmp_path / "budget")
    monkeypatch.setattr(session_agent, "_monotonic_time", lambda: budget.now)
    with budget.budget() as gate:
        await gate.read(Lane("machine.list"), mock.AsyncMock(return_value=b"{}"))
        reader = rig.reader()
        for _ in range(3):
            assert await reader.read("s1") == _named(None, None), "The name must wait."
        assert not rig.started, "A deferred read starts nothing."
        if source == "cache":
            await rig.cache("Reviewer")
            assert await reader.read("s1") == _named("Reviewer"), "Use it at once."
            return
        budget.now += 10
        assert await reader.read("s1") == _named("Online c1"), "Use the first slot."
        assert rig.started == ["agent-config c1"], "One command was enough."


@pytest.mark.asyncio
async def test_http_and_mcp_share_one_command(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Concurrent requests through both entry points agree and cost one start."""
    bound = functools.partial(SessionAgentDetails, executable=rig.executable)
    monkeypatch.setattr(agent_evidence, "SessionAgentDetails", bound)
    app = create_app(
        rig.store, AppConfig(studio_service=rig.studio, workspace_slug="leynos")
    )
    async with (
        served(app.with_mcp()) as origin,
        client_at(origin, asyncio.Event()) as mcp,
        httpx2.AsyncClient(base_url=origin) as http,
    ):
        row = await rig.store.session_projection("s1")
        assert row is not None, "The session was observed."
        scope = {
            "workspaceId": "w1",
            "sessionId": "s1",
            "lastEventId": row["lastEventId"],
        }
        first, second, tool = await asyncio.gather(
            http.get("/api/v1/sessions/s1/agent"),
            http.get("/api/v1/sessions/s1/agent"),
            mcp.call_tool("session_agent", scope),
        )
    assert first.json()["agent"]["configurationName"] == "Online c1", first.text
    assert tool.structuredContent, tool.content
    assert first.json()["agent"] == second.json()["agent"], "HTTP requests agree."
    assert tool.structuredContent["agent"] == first.json()["agent"], "MCP agrees."
    assert rig.started == ["agent-config c1"], "Three requests share one command."
