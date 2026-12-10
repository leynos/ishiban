"""Verify shared default-branch seeding for inspector lookups."""

import asyncio
import logging
import typing as typ

import pytest
from default_store_support import FailingReadStore
from diagnostic_assertions import assert_warning_contract
from storage_support import opened_store

from ishiban.default_branch_cache import DefaultBranchCache
from ishiban.domain import PullRequest
from ishiban.github_pr import _PullRequestLookup
from ishiban.inspector_api import _seed_shared_defaults
from ishiban.pull_request_details import PullRequestTitles

if typ.TYPE_CHECKING:
    import pathlib

    from ishiban.storage import Store

PR_URL = "https://github.com/example/project/pull/1"


def test_shared_defaults_seed_the_inspector_cache() -> None:
    """A shared fact seeds the inspector cache used by its lookups."""
    cache = DefaultBranchCache(clock=lambda: 10.0, wall_clock=lambda: 100.0)
    reader = PullRequestTitles(default_branches=cache)

    reader.seed_defaults({"example/project": ("main", 100.0, 100.0)})

    assert cache.get("example/project") == "main", (
        "The inspector must reuse a fresh shared repository default."
    )


@pytest.mark.asyncio
async def test_inspector_seed_failure_emits_a_bounded_category(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An unreadable shared store emits one bounded category."""
    reader = PullRequestTitles(default_branches=DefaultBranchCache())

    with caplog.at_level(logging.WARNING, logger="ishiban.inspector_api"):
        await _seed_shared_defaults(typ.cast("Store", FailingReadStore()), reader)

    assert_warning_contract(
        caplog,
        [
            (
                "ishiban.inspector_api",
                "PR target defaults unavailable category=storage",
            )
        ],
    )


@pytest.mark.asyncio
async def test_inspector_discovery_stays_local_until_collector_publishes(
    tmp_path: pathlib.Path,
) -> None:
    """Inspector discoveries stay local; collector facts seed the inspector."""
    reader = PullRequestTitles(
        lookup=_discovering_lookup,
        default_branches=DefaultBranchCache(
            clock=lambda: 10.0,
            wall_clock=lambda: 100.0,
        ),
    )

    titles = await reader.read([PR_URL])
    assert titles == {PR_URL: "Work"}, "The lookup title must be retained."
    assert reader.default_branches.get("example/project") == "develop", (
        "The inspector must reuse its process-local discovery."
    )

    async with opened_store(tmp_path) as store:
        assert await store.repository_defaults() == {}, (
            "An inspector discovery must not write the shared table."
        )
        collector = DefaultBranchCache()
        assert collector.get("example/project") is None, (
            "A collector cache must not see the inspector's local discovery."
        )

        collector.remember("example/project", "develop")
        await store.remember_repository_defaults(collector.facts())

        later = PullRequestTitles(default_branches=DefaultBranchCache())
        later.seed_defaults(await store.repository_defaults())
        assert later.default_branches.get("example/project") == "develop", (
            "Collector-published facts must seed a later inspector."
        )


async def _discovering_lookup(
    urls: list[str], *, default_branches: DefaultBranchCache | None = None
) -> _PullRequestLookup:
    """Return one title and its discovered repository default.

    Returns
    -------
    _PullRequestLookup
        The title and observed repository default for the requested URL.
    """
    _ = default_branches
    await asyncio.sleep(0)
    return _PullRequestLookup(
        records={
            PR_URL: PullRequest(
                url=PR_URL,
                status="open",
                title="Work",
                default_branch_name="develop",
            )
        },
        is_partial=False,
        default_branches={"example/project": "develop"},
    )


@pytest.mark.asyncio
async def test_inspector_read_advances_local_recency() -> None:
    """An inspector lookup protects a used repository from local eviction."""
    wall = [100.0]
    cache = DefaultBranchCache(
        clock=lambda: 10.0,
        wall_clock=lambda: wall[0],
        ttl_seconds=600.0,
        capacity=2,
    )
    cache.remember("example/a", "main")
    cache.remember("example/b", "main")
    reader = PullRequestTitles(lookup=_empty_lookup, default_branches=cache)
    wall[0] = 200.0

    await reader.read(["https://github.com/example/a/pull/1"])

    wall[0] = 300.0
    cache.remember("example/c", "main")

    assert cache.get("example/a") == "main", (
        "The inspector read must advance the used repository's recency."
    )
    assert cache.get("example/b") is None, (
        "The least recently used repository must be evicted."
    )
    assert cache.get("example/c") == "main", "The newest entry must survive."
    assert cache.facts()["example/a"] == ("main", 100.0, 200.0), (
        "Recording an inspector use must not extend the observation TTL."
    )


async def _empty_lookup(
    urls: list[str], *, default_branches: DefaultBranchCache | None = None
) -> _PullRequestLookup:
    """Return an empty successful lookup.

    Returns
    -------
    _PullRequestLookup
        No records and no discovered defaults.
    """
    _ = urls, default_branches
    await asyncio.sleep(0)
    return _PullRequestLookup(records={}, is_partial=False)
