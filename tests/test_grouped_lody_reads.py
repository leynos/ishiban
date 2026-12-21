"""Prove explicit observer ownership at both shared Lody cache boundaries."""

import asyncio
import functools
import types
import typing as typ
from unittest import mock

import pytest
from batch_activity_support import seed_unknown_sessions
from falcon import testing
from storage_support import opened_store

from ishiban.api import create_app
from ishiban.cached_lody_reads import CachedLodyReads
from ishiban.lazy_activity import LazyActivity
from ishiban.session_reads import ReadCapabilities, SessionReads, scoped_provider_reads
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
async def test_overlapping_generations_keep_private_immutable_readers() -> None:
    """A second attachment leaves the first generation and HTTP adapter intact."""
    reader = SessionShowReader("w1", "workspace")
    original = ReadCapabilities(
        recency=reader.read,
        for_group=lambda group: ReadCapabilities(
            recency=functools.partial(reader.read, group=group)
        ),
    )
    owner = ("local", "w1")
    providers = {owner: original}
    base = SessionReads(mock.Mock(), providers)
    try:
        with mock.patch.object(reader._reads, "read", return_value=None) as cache:
            async with scoped_provider_reads(base) as first:
                assert isinstance(first.reads.providers, types.MappingProxyType), (
                    "Freeze the generation's capabilities."
                )
                assert first.reads.semaphore is base.semaphore, "Share the read budget."
                outer = first.reads.providers[owner].recency
                assert outer is not None, "Keep recency available."
                async with scoped_provider_reads(base) as second:
                    assert first.group is not second.group, "Isolate pending work."
                    assert providers[owner] is original, "Never replace the base."
                    inner = second.reads.providers[owner].recency
                    assert inner is not None, "Bind the second callback."
                    await inner("child", 1)
                    cache.assert_awaited_with(("child", 1, None), group=second.group)
                await outer("child", 1)
                cache.assert_awaited_with(("child", 1, None), group=first.group)
                await reader.read("child", 1)
                cache.assert_awaited_with(("child", 1, None), group=None)
    finally:
        await reader.close()


@pytest.mark.asyncio
async def test_binding_failure_never_changes_any_caller_capability() -> None:
    """A later factory failure cannot leave the first provider bound to a dead group."""
    bind = mock.Mock(return_value=ReadCapabilities())
    failed = mock.Mock(side_effect=RuntimeError("cannot bind"))
    providers = {
        ("first", "w1"): ReadCapabilities(for_group=bind),
        ("second", "w2"): ReadCapabilities(for_group=failed),
    }
    base = SessionReads(mock.Mock(), providers)
    before = dict(providers)
    with pytest.raises(RuntimeError, match="cannot bind"):
        async with scoped_provider_reads(base):
            pytest.fail("No partially bound generation can start.")
    bind.assert_called_once()
    failed.assert_called_once_with(bind.call_args.args[0])
    assert providers == before, "Keep the unbound operations after a failure."
