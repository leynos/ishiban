"""Prove which history reads need a provider slot while both are taken."""

import asyncio
import collections
import contextlib
import dataclasses as dc
import typing as typ

import pytest
from session_history_support import (
    child_reads,
    observe_newer,
    revision_of,
    visible_history,
    with_lookup_signal,
)
from storage_support import opened_store

from ishiban.session_history import SessionHistoryReader
from ishiban.session_read_results import ReadResult, ReadStatus

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

    from ishiban.history_facts import SessionHistory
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
