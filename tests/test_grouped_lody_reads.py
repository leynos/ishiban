"""Prove explicit observer ownership at both shared Lody cache boundaries."""

import asyncio
import functools
import typing as typ
from unittest import mock

import pytest
from batch_activity_support import seed_unknown_sessions
from falcon import testing
from storage_support import opened_store

from ishiban.api import create_app
from ishiban.cached_lody_reads import CachedLodyReads
from ishiban.lazy_activity import LazyActivity
from ishiban.session_reads import ReadCapabilities, scoped_provider_reads
from ishiban.session_show import SessionShowReader
from ishiban.task_ownership import ReadGroup, cancel_and_reap, source_read_scope

if typ.TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.asyncio
@pytest.mark.parametrize("adapter", [LazyActivity, SessionShowReader])
async def test_shared_adapter_separates_groups_and_ungrouped_http(
    adapter: type[LazyActivity] | type[SessionShowReader],
) -> None:
    """One observer cannot claim a second observer's load or an HTTP flight."""
    reader = adapter("w1", "workspace")
    first, second = ReadGroup(), ReadGroup()
    started = asyncio.Event()
    calls = 0

    async def load(_key: object) -> None:
        """Wait until both observers and the HTTP caller have separate loads."""
        nonlocal calls
        calls += 1
        if calls == 3:
            started.set()
        await asyncio.Event().wait()

    with mock.patch.object(reader._reads, "_loader", load):
        tasks = [
            asyncio.create_task(reader.read("child", 1, group=first)),
            asyncio.create_task(reader.read("child", 1, group=second)),
            asyncio.create_task(reader.read("child", 1)),
            asyncio.create_task(reader.read("child", 1)),
        ]
        try:
            await asyncio.wait_for(started.wait(), timeout=2)
            assert len(first.pending) == len(second.pending) == 1, (
                "Own only one flight."
            )
            await cancel_and_reap(first.pending)
            assert tasks[0].cancelled(), "Cancel the first observer's waiter."
            assert all(not task.done() for task in tasks[1:]), "Preserve other waiters."
            assert calls == 3, "Both ungrouped HTTP calls share one load."
        finally:
            await cancel_and_reap(tasks)
            await reader.close()


@pytest.mark.asyncio
async def test_http_reads_do_not_inherit_the_callers_generation(tmp_path: Path) -> None:
    """A request run by the observer's task still uses the service flight."""
    async with opened_store(tmp_path) as store:
        await seed_unknown_sessions(store, ["child"])
        async with testing.ASGIConductor(create_app(store)) as api, source_read_scope():
            with mock.patch.object(CachedLodyReads, "read", return_value=None) as read:
                for route in ("activity", "agent"):
                    response = await api.simulate_get(f"/api/v1/sessions/child/{route}")
                    assert response.status_code == 200, (
                        "Keep unavailable reads partial."
                    )
    assert [call.kwargs for call in read.await_args_list] == [{"group": None}] * 2, (
        "HTTP activity and show must stay outside observer ownership."
    )


@pytest.mark.asyncio
async def test_reconnect_rebinds_only_the_collectors_private_readers() -> None:
    """A shared provider keeps the HTTP callback and receives a fresh group on retry."""
    reader = SessionShowReader("w1", "workspace")
    original = ReadCapabilities(
        recency=reader.read,
        for_group=lambda group: ReadCapabilities(
            recency=functools.partial(reader.read, group=group)
        ),
    )
    owner = ("local", "w1")
    providers = {owner: original}
    groups: list[ReadGroup] = []
    try:
        with mock.patch.object(reader._reads, "read", return_value=None) as cache:
            for _ in range(2):
                async with scoped_provider_reads(providers) as group:
                    groups.append(group)
                    recency = providers[owner].recency
                    assert recency is not None, "Keep recency available."
                    await recency("child", 1)
                    cache.assert_awaited_with(("child", 1, None), group=group)
                assert providers[owner] is original, "Restore the original binding."
            assert groups[0] is not groups[1], "Never reuse a retired flight group."
            await reader.read("child", 1)
            cache.assert_awaited_with(("child", 1, None), group=None)
    finally:
        await reader.close()
