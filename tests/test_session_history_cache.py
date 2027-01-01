"""Prove when a cached conversation may answer another read."""

import asyncio
import typing as typ
from unittest import mock

import pytest
import pytest_asyncio
from session_history_support import FakeTime, child_reader, visible_history
from storage_support import opened_store

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

    from ishiban.history_facts import SessionHistory
    from ishiban.session_history import SessionHistoryReader


class CachedChild(typ.NamedTuple):
    """Hold one cached conversation and the time that governs it."""

    reader: SessionHistoryReader
    revision: int
    load: mock.AsyncMock
    time_source: FakeTime


@pytest_asyncio.fixture
async def cached(tmp_path: Path) -> cabc.AsyncIterator[CachedChild]:
    """Cache one conversation at the start of scripted time.

    Yields
    ------
    CachedChild
        A reader whose provider has answered once.
    """
    time_source = FakeTime()
    load = mock.AsyncMock(return_value=visible_history("child", "Reply"))
    async with opened_store(tmp_path) as store:
        reader, revision = await child_reader(store, load, time_source=time_source)
        await reader.read("child", revision)
        yield CachedChild(reader, revision, load, time_source)


@pytest.mark.asyncio
async def test_forgotten_load_cannot_fill_the_cache(tmp_path: Path) -> None:
    """A load that was running at the refresh answers only its own caller."""
    started = asyncio.Event()
    release = asyncio.Event()
    texts = iter(("before", "after"))

    async def load(session_id: str, _revision: int) -> SessionHistory:
        """Answer in order once the test allows it.

        Returns
        -------
        SessionHistory
            The next scripted conversation.
        """
        started.set()
        await release.wait()
        return visible_history(session_id, next(texts))

    async with opened_store(tmp_path) as store:
        reader, revision = await child_reader(store, load)
        running = asyncio.create_task(reader.read("child", revision))
        async with asyncio.timeout(5):
            await started.wait()
            reader.forget("child", revision)
            release.set()
            before = await running
            after = await reader.read("child", revision)
    assert before.value == visible_history("child", "before"), "Answer the caller."
    assert after.value == visible_history("child", "after"), (
        "The refresh must not reuse a conversation read before it."
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("session_id", "offset", "calls"),
    [("child", 0, 2), ("other", 0, 1), ("child", 1, 1)],
    ids=["same-selection", "other-session", "other-revision"],
)
async def test_forget_is_limited_to_one_selection(
    tmp_path: Path, session_id: str, offset: int, calls: int
) -> None:
    """Refreshing one selection leaves every other conversation cached."""
    load = mock.AsyncMock(return_value=visible_history("child", "Reply"))
    async with opened_store(tmp_path) as store:
        reader, revision = await child_reader(store, load)
        await reader.read("child", revision)
        reader.forget(session_id, revision + offset)
        await reader.read("child", revision)
    assert load.await_count == calls, "Read again only for the forgotten selection."


@pytest.mark.asyncio
async def test_cached_text_expires_by_the_injected_clock(cached: CachedChild) -> None:
    """An early timer keeps the entry, and a read after expiry asks again."""
    reader, revision, load, time_source = cached
    time_source.now += 14
    time_source.fire(early=True)
    await reader.read("child", revision)
    assert load.await_count == 1, "Keep the text for fifteen seconds."
    assert [timer.due for timer in time_source.pending()] == [115.0], (
        "Wait only for the time that remains."
    )
    time_source.now += 1
    await reader.read("child", revision)
    assert load.await_count == 2, "Ask again once the text has expired."


@pytest.mark.asyncio
async def test_idle_text_is_released_by_the_scheduled_timer(
    cached: CachedChild,
) -> None:
    """The timer alone releases a conversation that nobody asks for again."""
    reader, revision, load, time_source = cached
    time_source.now += 15
    time_source.fire()
    # Wind the clock back: only the timer's removal can cause a miss now.
    time_source.now -= 15
    await reader.read("child", revision)
    assert load.await_count == 2, "The fired timer must have released the text."


@pytest.mark.asyncio
async def test_refresh_withdraws_the_expiry_timer(cached: CachedChild) -> None:
    """A forgotten conversation leaves no timer behind."""
    assert len(cached.time_source.pending()) == 1, "Schedule one expiry per entry."
    cached.reader.forget("child", cached.revision)
    assert not cached.time_source.pending(), "No timer may outlive its entry."
    await cached.reader.read("child", cached.revision)
    assert len(cached.time_source.pending()) == 1, "Schedule the new entry's expiry."


@pytest.mark.asyncio
async def test_real_timer_releases_idle_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The event loop releases the reply even without a subsequent cache read."""
    monkeypatch.setattr("ishiban.history_cache._RETENTION_SECONDS", 0.05)
    load = mock.AsyncMock(return_value=visible_history("child", "Reply"))
    async with opened_store(tmp_path) as store:
        reader, revision = await child_reader(store, load)
        await reader.read("child", revision)
        assert reader._cache.keys(), "The completed read must populate the cache."
        await asyncio.sleep(0.1)
        assert not reader._cache.keys(), "The real scheduler must drop idle text."
