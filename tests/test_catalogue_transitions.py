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
from storage_support import opened_store
from test_observation_ports import MemorySource

from ishiban.collector import Collector, CollectorOptions
from ishiban.enrichment_selection import catalogue_facts
from ishiban.observation import (
    CataloguePage,
    DiscoveredSession,
    ProtocolError,
    SourcePorts,
)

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
async def test_injected_source_only_starts_refresh(tmp_path: Path) -> None:
    """Readiness starts discovery without spawning any default adapter work."""
    refreshed = asyncio.Event()
    closed = asyncio.Event()
    probe = mock.AsyncMock()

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
        background_reader=probe,
        sleep=pause,
    )
    async with opened_store(tmp_path) as store:
        worker = Collector(store, "selector", options=options)
        worker.generation = await store.begin_generation()
        with mock.patch("ishiban.collector.source_tasks") as sweeps:
            async with asyncio.TaskGroup() as tasks:
                follow = tasks.create_task(worker._follow())
                await asyncio.wait_for(refreshed.wait(), timeout=3)
                follow.cancel()
            sweeps.assert_not_called()
        probe.assert_not_awaited()
        assert closed.is_set(), "Reap the stream when the owner is cancelled."
        assert await store.session_projection("peer"), "Publish the discovered row."
