"""Prove when a cached conversation may answer another read."""

import asyncio
import typing as typ
from unittest import mock

import pytest
from session_history_support import child_reader, visible_history
from storage_support import opened_store

if typ.TYPE_CHECKING:
    from pathlib import Path

    from ishiban.history_facts import SessionHistory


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
async def test_cached_text_expires_by_the_injected_clock(tmp_path: Path) -> None:
    """An early timer keeps the entry, and a read after expiry asks again."""
    now = 100.0
    load = mock.AsyncMock(return_value=visible_history("child", "Reply"))
    async with opened_store(tmp_path) as store:
        reader, revision = await child_reader(store, load, clock=lambda: now)
        await reader.read("child", revision)
        ((key, cached),) = reader._recent.items()
        now = 114.0
        reader._expire(key, cached.expires_at)
        await reader.read("child", revision)
        assert load.await_count == 1, "Keep the text for fifteen seconds."
        now = 115.0
        await reader.read("child", revision)
        assert load.await_count == 2, "Ask again once the text has expired."
