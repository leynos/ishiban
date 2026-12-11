"""Verify the shared repository default-branch store contract."""

import typing as typ

import pytest
from storage_support import opened_store

from ishiban.default_branch_cache import (
    DEFAULT_BRANCH_TTL_SECONDS,
    MAX_DEFAULT_BRANCH_ENTRIES,
    DefaultBranchCache,
    SharedDefaultBranchFact,
)

if typ.TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def clock() -> list[float]:
    """Return a mutable wall-clock reading for shared-store tests.

    Returns
    -------
    list of float
        Single-element reading; mutate ``clock[0]`` to advance time.
    """
    return [1000.0]


@pytest.mark.asyncio
async def test_repository_defaults_round_trip_and_expire(
    tmp_path: Path, clock: list[float]
) -> None:
    """Fresh shared defaults round-trip and expire at the cache TTL."""
    async with opened_store(tmp_path, wall_clock=lambda: clock[0]) as store:
        await store.remember_repository_defaults({
            "Example/One": SharedDefaultBranchFact("main", 1000.0, 1000.0),
            "example/two": SharedDefaultBranchFact("master", 900.0, 1000.0),
        })
        expected = {
            "Example/One": SharedDefaultBranchFact("main", 1000.0, 1000.0),
            "example/two": SharedDefaultBranchFact("master", 900.0, 1000.0),
        }
        assert await store.repository_defaults() == expected, (
            "Fresh shared defaults must round-trip."
        )

        clock[0] = 1000.0 + DEFAULT_BRANCH_TTL_SECONDS + 1
        assert await store.repository_defaults() == {}, (
            "Persisted defaults older than the TTL must be ignored."
        )


@pytest.mark.asyncio
async def test_repository_defaults_prune_to_the_bounded_capacity(
    tmp_path: Path, clock: list[float]
) -> None:
    """The shared store keeps only the newest bounded set of repositories."""
    clock[0] = 5000.0
    values = {
        f"example/{index}": SharedDefaultBranchFact(
            "main",
            4900.0 + index / 100,
            4900.0 + index / 100,
        )
        for index in range(MAX_DEFAULT_BRANCH_ENTRIES + 20)
    }
    async with opened_store(tmp_path, wall_clock=lambda: clock[0]) as store:
        await store.remember_repository_defaults(values)
        facts = await store.repository_defaults()

    assert len(facts) == MAX_DEFAULT_BRANCH_ENTRIES, (
        "The shared store must keep at most the configured capacity."
    )
    assert "example/0" not in facts, "The oldest repositories must be pruned."


@pytest.mark.asyncio
async def test_repository_defaults_keep_the_newest_observation(
    tmp_path: Path, clock: list[float]
) -> None:
    """A delayed writer cannot replace a newer shared observation."""
    async with opened_store(tmp_path, wall_clock=lambda: clock[0]) as store:
        await store.remember_repository_defaults({
            "example/one": SharedDefaultBranchFact("main", 1000.0, 1000.0)
        })
        await store.remember_repository_defaults({
            "example/one": SharedDefaultBranchFact("stale", 900.0, 1000.0)
        })
        assert await store.repository_defaults() == {
            "example/one": SharedDefaultBranchFact("main", 1000.0, 1000.0)
        }, "An older observation must not replace the shared value."

        await store.remember_repository_defaults({
            "example/one": SharedDefaultBranchFact("master", 1010.0, 1010.0)
        })
        assert await store.repository_defaults() == {
            "example/one": SharedDefaultBranchFact("master", 1010.0, 1010.0)
        }, "A newer observation must replace the shared value."


@pytest.mark.asyncio
async def test_seeding_preserves_shared_use_times(
    tmp_path: Path, clock: list[float]
) -> None:
    """A second process preserves use times and does not extend the TTL."""
    source = DefaultBranchCache(clock=lambda: 10.0, wall_clock=lambda: clock[0])
    source.seed("example/one", SharedDefaultBranchFact("main", 1000.0, 1000.0))
    clock[0] = 1100.0
    assert source.get("example/one") == "main", "The source must use the entry."
    source.record_use("example/one")
    async with opened_store(tmp_path, wall_clock=lambda: clock[0]) as store:
        await store.remember_repository_defaults(source.facts())

        clock[0] = 2000.0
        target = DefaultBranchCache(
            clock=lambda: 20.0, wall_clock=lambda: clock[0], capacity=2
        )
        persisted = await store.repository_defaults()
        for repository, fact in persisted.items():
            target.seed(repository, fact)
        facts = target.facts()
        assert facts["example/one"] == SharedDefaultBranchFact(
            "main", 1000.0, 1100.0
        ), "Seeding must preserve the shared use time, not the import time."

        await store.remember_repository_defaults(facts)
        stored = await store.repository_defaults()
    assert stored["example/one"] == SharedDefaultBranchFact("main", 1000.0, 1100.0), (
        "Publishing a seeded entry must not extend its observation or use times."
    )


@pytest.mark.asyncio
async def test_seeding_restores_shared_lru_order(
    tmp_path: Path, clock: list[float]
) -> None:
    """Seeding from the store restores shared recency for local eviction."""
    async with opened_store(tmp_path, wall_clock=lambda: clock[0]) as store:
        await store.remember_repository_defaults({
            "example/old": SharedDefaultBranchFact("main", 1000.0, 1000.0),
            "example/new": SharedDefaultBranchFact("main", 1000.0, 1050.0),
        })
        target = DefaultBranchCache(
            clock=lambda: 10.0, wall_clock=lambda: clock[0], capacity=2
        )
        for repository, fact in (await store.repository_defaults()).items():
            target.seed(repository, fact)
        target.seed("example/added", SharedDefaultBranchFact("main", 1000.0, 1100.0))
        facts = target.facts()

    assert "example/old" not in facts, (
        "The least recently used shared entry must be evicted first."
    )
    assert {"example/new", "example/added"} <= set(facts), (
        "More recently used shared entries must survive local eviction."
    )


@pytest.mark.asyncio
async def test_repository_defaults_prune_by_last_use(
    tmp_path: Path, clock: list[float]
) -> None:
    """Frequent use protects an older observation from capacity pruning."""
    clock[0] = 5000.0
    values = {
        f"example/{index}": SharedDefaultBranchFact(
            "main", 4000.0 + index, 4000.0 + index
        )
        for index in range(MAX_DEFAULT_BRANCH_ENTRIES)
    }
    async with opened_store(tmp_path, wall_clock=lambda: clock[0]) as store:
        await store.remember_repository_defaults(values)
        await store.remember_repository_defaults({
            "example/frequent": SharedDefaultBranchFact("trunk", 4000.0, 5000.0)
        })
        facts = await store.repository_defaults()

    assert "example/frequent" in facts, (
        "The most recently used repository must survive pruning."
    )
    assert "example/0" not in facts, (
        "The least recently used repository must be pruned even when another "
        "entry has an older observation."
    )
