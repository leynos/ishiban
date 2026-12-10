"""Verify the shared repository default-branch store contract."""

import typing as typ

import pytest
from storage_support import opened_store

from ishiban.default_branch_cache import (
    DEFAULT_BRANCH_TTL_SECONDS,
    MAX_DEFAULT_BRANCH_ENTRIES,
)

if typ.TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def now(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Drive the shared store's wall clock from one mutable reading.

    Returns
    -------
    list of float
        Single-element clock reading; mutate ``now[0]`` to advance time.
    """
    reading = [1000.0]
    monkeypatch.setattr(
        "ishiban.storage.repository_default_store.time.time", lambda: reading[0]
    )
    return reading


@pytest.mark.asyncio
async def test_repository_defaults_round_trip_and_expire(
    tmp_path: Path, now: list[float]
) -> None:
    """Fresh shared defaults round-trip and expire at the cache TTL."""
    async with opened_store(tmp_path) as store:
        await store.remember_repository_defaults({
            "Example/One": ("main", 1000.0, 1000.0),
            "example/two": ("master", 900.0, 1000.0),
        })
        assert await store.repository_defaults() == {
            "Example/One": ("main", 1000.0),
            "example/two": ("master", 900.0),
        }, "Fresh shared defaults must round-trip."

        now[0] = 1000.0 + DEFAULT_BRANCH_TTL_SECONDS + 1
        assert await store.repository_defaults() == {}, (
            "Persisted defaults older than the TTL must be ignored."
        )


@pytest.mark.asyncio
async def test_repository_defaults_prune_to_the_bounded_capacity(
    tmp_path: Path, now: list[float]
) -> None:
    """The shared store keeps only the newest bounded set of repositories."""
    now[0] = 5000.0
    values = {
        f"example/{index}": (
            "main",
            4900.0 + index / 100,
            4900.0 + index / 100,
        )
        for index in range(MAX_DEFAULT_BRANCH_ENTRIES + 20)
    }
    async with opened_store(tmp_path) as store:
        await store.remember_repository_defaults(values)
        facts = await store.repository_defaults()

    assert len(facts) == MAX_DEFAULT_BRANCH_ENTRIES, (
        "The shared store must keep at most the configured capacity."
    )
    assert "example/0" not in facts, "The oldest repositories must be pruned."


@pytest.mark.asyncio
async def test_repository_defaults_keep_the_newest_observation(
    tmp_path: Path, now: list[float]
) -> None:
    """A delayed writer cannot replace a newer shared observation."""
    async with opened_store(tmp_path) as store:
        await store.remember_repository_defaults({
            "example/one": ("main", 1000.0, 1000.0)
        })
        await store.remember_repository_defaults({
            "example/one": ("stale", 900.0, 1000.0)
        })
        assert await store.repository_defaults() == {"example/one": ("main", 1000.0)}, (
            "An older observation must not replace the shared value."
        )

        await store.remember_repository_defaults({
            "example/one": ("master", 1010.0, 1010.0)
        })
        assert await store.repository_defaults() == {
            "example/one": ("master", 1010.0)
        }, "A newer observation must replace the shared value."


@pytest.mark.asyncio
async def test_repository_defaults_prune_by_last_use(
    tmp_path: Path, now: list[float]
) -> None:
    """Frequent use protects an older observation from capacity pruning."""
    now[0] = 5000.0
    values = {
        f"example/{index}": ("main", 4000.0 + index, 4000.0 + index)
        for index in range(MAX_DEFAULT_BRANCH_ENTRIES)
    }
    async with opened_store(tmp_path) as store:
        await store.remember_repository_defaults(values)
        await store.remember_repository_defaults({
            "example/frequent": ("trunk", 4000.0, 5000.0)
        })
        facts = await store.repository_defaults()

    assert "example/frequent" in facts, (
        "The most recently used repository must survive pruning."
    )
    assert "example/0" not in facts, (
        "The least recently used repository must be pruned even when another "
        "entry has an older observation."
    )
