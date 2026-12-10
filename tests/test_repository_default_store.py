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


@pytest.mark.asyncio
async def test_repository_defaults_round_trip_and_expire(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fresh shared defaults round-trip and expire at the cache TTL."""
    now = [1000.0]
    monkeypatch.setattr(
        "ishiban.storage.repository_default_store.time.time", lambda: now[0]
    )
    async with opened_store(tmp_path) as store:
        await store.remember_repository_defaults({
            "Example/One": ("main", 1000.0),
            "example/two": ("master", 900.0),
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
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The shared store keeps only the newest bounded set of repositories."""
    now = [5000.0]
    monkeypatch.setattr(
        "ishiban.storage.repository_default_store.time.time", lambda: now[0]
    )
    values = {
        f"example/{index}": ("main", 4900.0 + index / 100)
        for index in range(MAX_DEFAULT_BRANCH_ENTRIES + 20)
    }
    async with opened_store(tmp_path) as store:
        await store.remember_repository_defaults(values)
        facts = await store.repository_defaults()

    assert len(facts) == MAX_DEFAULT_BRANCH_ENTRIES, (
        "The shared store must keep at most the configured capacity."
    )
    assert "example/0" not in facts, "The oldest repositories must be pruned."
