"""Exercise catalogue transitions from source readiness to sweep selection.

Generated pages check the membership rule in enrichment_selection. A real
collector with a memory source verifies publication without auxiliary reads.
"""

import asyncio
import typing as typ
from unittest import mock

import pytest
from hypothesis import given
from hypothesis import strategies as st
from quiet_poll_support import shared_permits
from storage_support import opened_store
from test_observation_ports import MemorySource

from ishiban.collector import Collector, CollectorOptions
from ishiban.collector_catalogue import CatalogueBuilder
from ishiban.collector_health import SourceHealth
from ishiban.default_branch_cache import DefaultBranchCache
from ishiban.enrichment_selection import catalogue_facts
from ishiban.observation import (
    CataloguePage,
    DiscoveredSession,
    ProtocolError,
    SourcePorts,
)
from ishiban.task_ownership import cancel_and_reap

if typ.TYPE_CHECKING:
    from pathlib import Path


@given(st.lists(st.sampled_from(["", "a", "b", "c"])))
def test_only_distinct_nonempty_identities_are_valid(ids: list[str]) -> None:
    """Ambiguous pages must fail before publication, including partial pages."""
    page = CataloguePage(
        workspace_id="w1", sessions=[DiscoveredSession(id=key) for key in ids]
    )
    if "" in ids or len(ids) != len(set(ids)):
        with pytest.raises(ProtocolError, match="missing or duplicate"):
            page.require_workspace("w1")
    else:
        page.require_workspace("w1")


@given(
    st.lists(st.tuples(st.booleans(), st.lists(st.sampled_from("abc"), unique=True)))
)
def test_partial_updates_keep_complete_membership(
    pages: list[tuple[bool, list[str]]],
) -> None:
    """Only complete pages replace members or change their order."""
    expected: dict[str, int] = {}
    facts = catalogue_facts([])
    for timestamp, (complete, ids) in enumerate(pages):
        members = ids if complete else list(expected)
        expected = {key: timestamp if key in ids else expected[key] for key in members}
        facts = catalogue_facts(
            [DiscoveredSession(id=key, last_message_at=timestamp) for key in ids],
            prior=None if complete else facts,
        )
        assert [(row.session_id, row.last_message_at) for row in facts] == list(
            expected.items()
        ), "Refresh known members in place until the next complete page."


@pytest.mark.asyncio
async def test_injected_source_only_starts_refresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Readiness starts discovery without spawning any default adapter work."""
    refreshed = asyncio.Event()
    closed = asyncio.Event()

    async def pause(_delay: float) -> None:
        """Signal the first completed refresh and wait for collector shutdown."""
        refreshed.set()
        await asyncio.Event().wait()

    source = MemorySource(
        CataloguePage(workspace_id="w1", sessions=[DiscoveredSession(id="peer")]),
        closed=closed,
    )
    options = CollectorOptions(
        source_ports=SourcePorts(source, source.observe),
        github=False,
        sleep=pause,
    )
    async with opened_store(tmp_path) as store:
        probe = mock.AsyncMock()
        monkeypatch.setattr("ishiban.collector.read_background_tasks", probe)
        worker = Collector.primary(store, "selector", options=options)
        worker.generation = await store.begin_generation()
        with mock.patch("ishiban.collector.observed_task") as sweeps:
            async with asyncio.TaskGroup() as tasks:
                follow = tasks.create_task(worker._follow())
                await asyncio.wait_for(refreshed.wait(), timeout=3)
                follow.cancel()
            sweeps.assert_not_called()
        probe.assert_not_awaited()
        assert closed.is_set(), "Reap the stream when the owner is cancelled."
        assert await store.session_projection("peer"), "Publish the discovered row."


def test_source_cannot_silently_mask_a_background_reader() -> None:
    """Refuse ambiguous wiring before a reader or process is created."""
    source = MemorySource(CataloguePage(workspace_id="w1", sessions=[]))
    with pytest.raises(ValueError, match=r"source_ports.*background_reader"):
        CollectorOptions(
            source_ports=SourcePorts(source, source.observe),
            background_reader=mock.AsyncMock(),
        )


@pytest.mark.asyncio
async def test_reader_resources_belong_to_one_collector(tmp_path: Path) -> None:
    """Reusing configuration must not share state or permits across collectors."""
    options = CollectorOptions(github=False)
    async with opened_store(tmp_path) as store:
        first = Collector.primary(store, "selector", options=options)
        second = Collector.primary(store, "selector", options=options)
        assert first.lody_semaphore is not second.lody_semaphore, "Own each budget."
        assert first.background_tasks is not second.background_tasks, (
            "Own each tracker."
        )
        assert first.live_background.tracker is first.background_tasks, (
            "Use shared membership."
        )
        assert first.lody_semaphore is shared_permits(
            first.live_background.semaphore
        ), "Budget native reads."
        assert first.activity_enrichment.semaphore is first.lody_semaphore, (
            "Budget enrichment."
        )


@pytest.mark.asyncio
async def test_only_a_complete_catalogue_can_start_enrichment(tmp_path: Path) -> None:
    """Partial facts update known sessions without admitting new sweep members."""
    async with opened_store(tmp_path) as store:
        enricher = Collector.primary(store, "selector").activity_enrichment
        known = DiscoveredSession(id="a", last_message_at=1)
        other = DiscoveredSession(id="b")
        enricher.note_partial_catalogue([other])
        assert not enricher._has_catalogue.is_set(), "Do not start a partial sweep."
        assert not enricher._catalogue_sessions, "No members before first completion."
        enricher.replace_catalogue([known])
        assert enricher._has_catalogue.is_set(), "Complete membership starts sweeps."
        updated = DiscoveredSession(id="a", last_message_at=2)
        enricher.note_partial_catalogue([updated, other])
        assert enricher._catalogue_sessions == catalogue_facts([updated]), (
            "Refresh a without admitting b."
        )
        enricher.replace_catalogue([other])
        assert enricher._catalogue_sessions == catalogue_facts([other]), (
            "A later complete page replaces every member."
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["default", "injected", "disabled"])
async def test_source_tasks_match_reader_availability_and_policy(
    tmp_path: Path, mode: str
) -> None:
    """A ready source owns refresh plus only the eligible auxiliary workers."""
    match mode:
        case "injected":
            source = MemorySource(CataloguePage(workspace_id="w1", sessions=[]))
            options = CollectorOptions(source_ports=SourcePorts(source, source.observe))
        case "disabled":
            options = CollectorOptions(auxiliary_tasks=False)
        case _:
            options = CollectorOptions()
    async with opened_store(tmp_path) as store:
        worker = Collector.primary(store, "selector", options=options)
        expected = [worker._refresh.__qualname__]
        if mode == "default":
            expected.extend([
                worker.polls.run.__qualname__,
                worker.activity_enrichment.run_forever.__qualname__,
            ])
        tasks = worker._source_tasks(None, SourceHealth())
        try:
            # Inspect before yielding so no worker can reach its transport.
            actual = [task.get_stack(limit=1)[0].f_code.co_qualname for task in tasks]
            assert sorted(actual) == sorted(expected), (
                "Start each eligible worker once."
            )
        finally:
            await cancel_and_reap(tasks)
        assert all(task.cancelled() for task in tasks), "Reap every scheduled worker."


def test_the_catalogue_carries_the_log_identifiers() -> None:
    """The event log can only filter by what the collector copies."""
    builder = CatalogueBuilder(
        stack_facts={}, default_branch_cache=DefaultBranchCache()
    )
    session = DiscoveredSession(
        id="s1",
        machine_id="machine",
        title="Example",
        is_archived=False,
        agent_config_id="provider-a",
        latest_user_msg_id="message-1",
    )
    entry = builder.build(session, [])
    assert (entry.agent_config_id, entry.latest_user_msg_id) == (
        "provider-a",
        "message-1",
    ), "Copy both identifiers."
