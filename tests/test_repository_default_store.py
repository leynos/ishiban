"""Verify the shared repository default-branch store contract."""

import typing as typ

import pytest
from storage_support import opened_store

from ishiban.default_branch_cache import (
    DEFAULT_BRANCH_TTL_SECONDS,
    MAX_DEFAULT_BRANCH_ENTRIES,
    DefaultBranchCache,
)

if typ.TYPE_CHECKING:
    from pathlib import Path

    from ishiban.storage import Store


@pytest.fixture
def clock() -> list[float]:
    """Return a mutable wall-clock reading for shared-store tests.

    Returns
    -------
    list of float
        Single-element reading; mutate ``clock[0]`` to advance time.
    """
    return [1000.0]


async def _remember(
    store: Store,
    clock: list[float],
    values: dict[str, tuple[str, float, float]],
) -> None:
    """Write shared defaults through the injected wall clock."""
    await store.remember_repository_defaults(values, wall_clock=lambda: clock[0])


async def _defaults(
    store: Store, clock: list[float]
) -> dict[str, tuple[str, float, float]]:
    """Read unexpired shared defaults through the injected wall clock.

    Returns
    -------
    dict[str, tuple[str, float, float]]
        Branch facts keyed by repository.
    """
    return await store.repository_defaults(wall_clock=lambda: clock[0])


@pytest.mark.asyncio
async def test_repository_defaults_round_trip_and_expire(
    tmp_path: Path, clock: list[float]
) -> None:
    """Fresh shared defaults round-trip and expire at the cache TTL."""
    async with opened_store(tmp_path) as store:
        await _remember(
            store,
            clock,
            {
                "Example/One": ("main", 1000.0, 1000.0),
                "example/two": ("master", 900.0, 1000.0),
            },
        )
        expected = {
            "Example/One": ("main", 1000.0, 1000.0),
            "example/two": ("master", 900.0, 1000.0),
        }
        assert await _defaults(store, clock) == expected, (
            "Fresh shared defaults must round-trip."
        )

        clock[0] = 1000.0 + DEFAULT_BRANCH_TTL_SECONDS + 1
        assert await _defaults(store, clock) == {}, (
            "Persisted defaults older than the TTL must be ignored."
        )


@pytest.mark.asyncio
async def test_repository_defaults_prune_to_the_bounded_capacity(
    tmp_path: Path, clock: list[float]
) -> None:
    """The shared store keeps only the newest bounded set of repositories."""
    clock[0] = 5000.0
    values = {
        f"example/{index}": (
            "main",
            4900.0 + index / 100,
            4900.0 + index / 100,
        )
        for index in range(MAX_DEFAULT_BRANCH_ENTRIES + 20)
    }
    async with opened_store(tmp_path) as store:
        await _remember(store, clock, values)
        facts = await _defaults(store, clock)

    assert len(facts) == MAX_DEFAULT_BRANCH_ENTRIES, (
        "The shared store must keep at most the configured capacity."
    )
    assert "example/0" not in facts, "The oldest repositories must be pruned."


@pytest.mark.asyncio
async def test_repository_defaults_keep_the_newest_observation(
    tmp_path: Path, clock: list[float]
) -> None:
    """A delayed writer cannot replace a newer shared observation."""
    async with opened_store(tmp_path) as store:
        await _remember(store, clock, {"example/one": ("main", 1000.0, 1000.0)})
        await _remember(store, clock, {"example/one": ("stale", 900.0, 1000.0)})
        assert await _defaults(store, clock) == {
            "example/one": ("main", 1000.0, 1000.0)
        }, "An older observation must not replace the shared value."

        await _remember(store, clock, {"example/one": ("master", 1010.0, 1010.0)})
        assert await _defaults(store, clock) == {
            "example/one": ("master", 1010.0, 1010.0)
        }, "A newer observation must replace the shared value."


@pytest.mark.asyncio
async def test_seeding_preserves_shared_use_times(
    tmp_path: Path, clock: list[float]
) -> None:
    """A second process preserves use times and does not extend the TTL."""
    source = DefaultBranchCache(clock=lambda: 10.0, wall_clock=lambda: clock[0])
    source.seed("example/one", ("main", 1000.0, 1000.0))
    clock[0] = 1100.0
    assert source.get("example/one") == "main", "The source must use the entry."
    async with opened_store(tmp_path) as store:
        await _remember(store, clock, source.facts())

        clock[0] = 2000.0
        target = DefaultBranchCache(
            clock=lambda: 20.0, wall_clock=lambda: clock[0], capacity=2
        )
        persisted = await _defaults(store, clock)
        for repository, fact in persisted.items():
            target.seed(repository, fact)
        facts = target.facts()
        assert facts["example/one"] == ("main", 1000.0, 1100.0), (
            "Seeding must preserve the shared use time, not the import time."
        )

        await _remember(store, clock, facts)
        stored = await _defaults(store, clock)
    assert stored["example/one"] == ("main", 1000.0, 1100.0), (
        "Publishing a seeded entry must not extend its observation or use times."
    )


@pytest.mark.asyncio
async def test_repository_defaults_prune_by_last_use(
    tmp_path: Path, clock: list[float]
) -> None:
    """Frequent use protects an older observation from capacity pruning."""
    clock[0] = 5000.0
    values = {
        f"example/{index}": ("main", 4000.0 + index, 4000.0 + index)
        for index in range(MAX_DEFAULT_BRANCH_ENTRIES)
    }
    async with opened_store(tmp_path) as store:
        await _remember(store, clock, values)
        await _remember(store, clock, {"example/frequent": ("trunk", 4000.0, 5000.0)})
        facts = await _defaults(store, clock)

    assert "example/frequent" in facts, (
        "The most recently used repository must survive pruning."
    )
    assert "example/0" not in facts, (
        "The least recently used repository must be pruned even when another "
        "entry has an older observation."
    )
