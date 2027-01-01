"""Prove which history reads need a provider slot while both are taken."""

import asyncio
import collections
import contextlib
import dataclasses as dc
import typing as typ
from unittest import mock

import pytest
from session_history_support import (
    child_reads,
    observe_newer,
    revision_of,
    visible_history,
    with_lookup_signal,
)
from storage_support import opened_store

from ishiban.domain import AgentDetails
from ishiban.session_history import SessionHistoryReader
from ishiban.session_read_results import ReadResult, ReadStatus

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

    from ishiban.history_facts import SessionHistory
    from ishiban.session_registry import ExternalSessionRef
    from ishiban.storage import Store


@dc.dataclass(slots=True)
class HeldProvider:
    """Answer the first read at once, then hold later reads until released."""

    free_reads: int = 0
    calls: collections.Counter[str] = dc.field(default_factory=collections.Counter)
    is_full: asyncio.Event = dc.field(default_factory=asyncio.Event)
    release: asyncio.Event = dc.field(default_factory=asyncio.Event)
    release_other: asyncio.Event | None = None

    async def __call__(self, session_id: str, _revision: int) -> SessionHistory:
        """Count the read, and report when two later reads hold the slots.

        Returns
        -------
        SessionHistory
            One message for the session that was asked for.
        """
        self.calls[session_id] += 1
        held = self.calls.total() - self.free_reads
        if held == 2:
            self.is_full.set()
        if held > 0:
            if session_id != "child" and self.release_other is not None:
                await self.release_other.wait()
            else:
                await self.release.wait()
        return visible_history(session_id, "Reply")


@pytest.mark.asyncio
async def test_cached_history_needs_no_provider_slot(tmp_path: Path) -> None:
    """Two slow providers cannot delay a conversation that is already cached."""
    provider = HeldProvider(free_reads=1)
    async with opened_store(tmp_path) as store, asyncio.timeout(10):
        reads, revision = await child_reads(store, provider, others=("a", "b"))
        reader = SessionHistoryReader(reads)
        await reader.read("child", revision)
        async with asyncio.TaskGroup() as group:
            for name in ("a", "b"):
                group.create_task(reader.read(name, await revision_of(store, name)))
            await provider.is_full.wait()
            try:
                async with asyncio.timeout(3):
                    cached = await reader.read("child", revision)
            finally:
                provider.release.set()
    assert cached.value == visible_history("child", "Reply"), "Serve the cached text."
    assert provider.calls["child"] == 1, "The cached read must not ask again."


@contextlib.asynccontextmanager
async def _queued_child(
    store: Store, provider: HeldProvider, other: str
) -> cabc.AsyncIterator[asyncio.Task[ReadResult[SessionHistory]]]:
    """Queue a read of the child behind one of its own and one of ``other``.

    Yields
    ------
    asyncio.Task[ReadResult[SessionHistory]]
        The waiting read, which has finished when the block ends.
    """
    # Only a child may free the first slot. If the unrelated read wins
    # that race, the queued lookup can legitimately miss an empty cache.
    provider.release_other = asyncio.Event()
    others = () if other == "child" else (other,)
    reads, revision = await child_reads(store, provider, others=others)
    reads, has_looked = with_lookup_signal(reads)
    reader = SessionHistoryReader(reads)
    async with asyncio.timeout(10), asyncio.TaskGroup() as group:
        for name in ("child", other):
            group.create_task(reader.read(name, await revision_of(store, name)))
        await provider.is_full.wait()
        # Both slot holders have finished their lookups, so only this one is left.
        has_looked.clear()
        queued = group.create_task(reader.read("child", revision))
        try:
            await has_looked.wait()
            yield queued
            provider.release.set()
            await queued
        finally:
            provider.release.set()
            provider.release_other.set()


@pytest.mark.asyncio
async def test_queued_read_reuses_a_reply_cached_while_it_waited(
    tmp_path: Path,
) -> None:
    """A read that missed at first looks again once it holds a slot."""
    provider = HeldProvider()
    async with (
        opened_store(tmp_path) as store,
        _queued_child(store, provider, "a") as queued,
    ):
        assert not queued.done(), "The read must wait for a slot."
    assert queued.result().value == visible_history("child", "Reply"), "Answer it."
    assert provider.calls["child"] == 1, "One provider read must serve both."


@pytest.mark.asyncio
async def test_queued_read_rechecks_the_revision(tmp_path: Path) -> None:
    """Evidence that arrives during the wait stops the provider read."""
    provider = HeldProvider()
    async with (
        opened_store(tmp_path) as store,
        _queued_child(store, provider, "child") as queued,
    ):
        await observe_newer(store, "child")
    assert queued.result().status is ReadStatus.STALE, "Refuse the older revision."
    assert provider.calls["child"] == 2, "A stale selection must not reach Lody."


@pytest.mark.asyncio
async def test_confirmation_rejects_progress_during_generation_lookup(
    tmp_path: Path,
) -> None:
    """A turn arriving during confirmation invalidates the joined evidence."""
    async with opened_store(tmp_path) as store:
        reads, revision = await child_reads(store, HeldProvider(free_reads=1))
        result = await SessionHistoryReader(reads).read("child", revision)

        async def advancing(owner: ExternalSessionRef) -> int | None:
            """Advance the projection without changing the connection.

            Returns
            -------
            int | None
                The same generation seen by the initial read.
            """
            await observe_newer(store, "child")
            return await reads.queries.generation(owner)

        queries = dc.replace(reads.queries, generation=advancing)
        reader = SessionHistoryReader(dc.replace(reads, queries=queries))
        confirmed = await reader.confirm("child", revision, result)
    assert confirmed.status is ReadStatus.STALE, "Reject the outdated evidence."


@pytest.mark.asyncio
async def test_history_leaves_all_shared_permits_available(tmp_path: Path) -> None:
    """An agent lookup can take the fourth shared permit during two slow reads."""
    provider = HeldProvider()
    agent = AgentDetails(agent_type="worker")
    async with opened_store(tmp_path) as store, asyncio.timeout(10):
        reads, revision = await child_reads(store, provider, others=("a", "b"))
        projection = await reads.queries.projection("b")
        assert projection is not None, "The agent lookup needs a visible session."
        reader = SessionHistoryReader(reads)
        async with asyncio.TaskGroup() as group:
            group.create_task(reader.read("child", revision))
            group.create_task(reader.read("a", await revision_of(store, "a")))
            await provider.is_full.wait()
            try:
                async with asyncio.timeout(3), contextlib.AsyncExitStack() as permits:
                    for _ in range(3):
                        await permits.enter_async_context(reads.semaphore)
                    result = await reads.lookup(
                        "b",
                        projection,
                        lambda _: mock.AsyncMock(return_value=agent),
                        show=True,
                    )
                    assert result.value == agent, "Leave even the fourth permit free."
            finally:
                provider.release.set()


@pytest.mark.asyncio
async def test_isolated_reads_replace_both_budgets(tmp_path: Path) -> None:
    """A source-specific budget cannot override the new permit count."""
    async with opened_store(tmp_path) as store:
        reads, _ = await child_reads(store)
        parent = dc.replace(reads, source_budgets={"lody": asyncio.Semaphore(1)})
        separate = parent.isolated(slots=2, timeout=7.5)
        assert not separate.source_budgets, "Remove every inherited source limit."
        assert separate.timeout == pytest.approx(7.5), "Use the requested deadline."
        async with asyncio.timeout(3), separate.semaphore, separate.semaphore:
            assert separate.semaphore.locked(), "Allow exactly two reads."
            assert not parent.semaphore.locked(), "Preserve the parent's permits."
