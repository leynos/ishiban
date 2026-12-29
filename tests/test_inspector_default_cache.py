"""Verify shared default-branch seeding for inspector lookups."""

import asyncio
import logging
import typing as typ

import pytest
from default_store_support import FailingReadStore
from diagnostic_assertions import assert_warning_contract
from storage_support import opened_store

from ishiban.collector_defaults import SharedDefaultsStatus
from ishiban.default_branch_cache import DefaultBranchCache, SharedDefaultBranchFact
from ishiban.domain import PullRequest
from ishiban.github_pr import PullRequestLookupResult
from ishiban.pull_request_details import (
    PullRequestLookup,
    PullRequestTitles,
)
from ishiban.session_inspection import (
    seed_title_defaults,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from ishiban.storage import Store

PR_URL = "https://github.com/example/project/pull/1"
A_URL = "https://github.com/example/a/pull/1"


def test_shared_defaults_seed_the_inspector_cache() -> None:
    """A shared fact seeds the inspector cache used by its lookups."""
    cache = DefaultBranchCache(clock=lambda: 10.0, wall_clock=lambda: 100.0)
    reader = PullRequestTitles(default_branches=cache)

    reader.seed_defaults({
        "example/project": SharedDefaultBranchFact("main", 100.0, 100.0)
    })

    assert cache.get("example/project") == "main", (
        "The inspector must reuse a fresh shared repository default."
    )


@pytest.mark.asyncio
async def test_inspector_seed_failure_emits_a_bounded_category(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An unreadable shared store emits one bounded category."""
    reader = PullRequestTitles(default_branches=DefaultBranchCache())

    with caplog.at_level(logging.WARNING, logger="ishiban.session_inspection"):
        status = await seed_title_defaults(
            typ.cast("Store", FailingReadStore()), reader
        )

    assert status is SharedDefaultsStatus.STORAGE, (
        "An unreadable shared store must return an explicit storage status."
    )
    assert_warning_contract(
        caplog,
        [
            (
                "ishiban.session_inspection",
                "PR target defaults unavailable category=storage",
            )
        ],
    )


def _discovering_reader() -> PullRequestTitles:
    """Return a reader that discovers one title and repository default.

    Returns
    -------
    PullRequestTitles
        Reader bound to the deterministic discovering lookup.
    """
    return PullRequestTitles(
        lookup=_discovering_lookup,
        default_branches=DefaultBranchCache(
            clock=lambda: 10.0,
            wall_clock=lambda: 100.0,
        ),
    )


@pytest.mark.asyncio
async def test_inspector_discovery_stays_local_until_collector_publishes(
    tmp_path: pathlib.Path,
) -> None:
    """Inspector discoveries stay local; collector facts seed the inspector."""
    reader = _discovering_reader()

    refresh = await reader.refresh([PR_URL])
    assert refresh.titles == {PR_URL: "Work"}, "The lookup title must be retained."
    assert await reader.read([PR_URL]) == {PR_URL: "Work"}, (
        "The read-only query must serve the refreshed title."
    )
    assert reader.default_branch(PR_URL) == "develop", (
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
        assert (
            later.default_branch("https://github.com/example/project/pull/2")
            == "develop"
        ), "Collector-published facts must seed a later inspector."


async def _discovering_lookup(
    urls: list[str], *, default_branches: DefaultBranchCache | None = None
) -> PullRequestLookupResult:
    """Return one title and its discovered repository default.

    Returns
    -------
    PullRequestLookupResult
        The title and observed repository default for the requested URL.
    """
    _ = default_branches
    await asyncio.sleep(0)
    return PullRequestLookupResult(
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


def _lookup_returning(defaults: dict[str, str]) -> PullRequestLookup:
    """Return a lookup stub that reports no records and ``defaults``.

    Returns
    -------
    PullRequestLookup
        An async lookup reporting the supplied discovered defaults.
    """

    async def lookup(
        urls: list[str], *, default_branches: DefaultBranchCache | None = None
    ) -> PullRequestLookupResult:
        """Return no records and the supplied discovered defaults.

        Returns
        -------
        PullRequestLookupResult
            No title records and the supplied discovered defaults.
        """
        _ = urls, default_branches
        await asyncio.sleep(0)
        return PullRequestLookupResult(
            records={},
            is_partial=False,
            default_branches=defaults,
        )

    return lookup


def _two_entry_cache(
    *,
    clock: cabc.Callable[[], float],
    wall_clock: cabc.Callable[[], float],
) -> DefaultBranchCache:
    """Return a two-entry cache holding ``example/a`` and ``example/b``.

    Returns
    -------
    DefaultBranchCache
        Cache whose next insertion evicts its least recently used entry.
    """
    cache = DefaultBranchCache(
        clock=clock,
        wall_clock=wall_clock,
        ttl_seconds=600.0,
        capacity=2,
    )
    cache.remember("example/a", "main")
    cache.remember("example/b", "main")
    return cache


def _assert_used_default_survives(cache: DefaultBranchCache, *, message: str) -> None:
    """Assert the used default survived without an observation TTL change."""
    assert cache.get("example/a") == "main", message
    assert "example/b" not in cache.facts(), "The LRU repository must be evicted."
    assert cache.facts()["example/a"] == SharedDefaultBranchFact(
        "main", 100.0, 200.0
    ), "Recording an inspector use must not extend the observation TTL."


@pytest.mark.asyncio
async def test_inspector_read_advances_local_recency() -> None:
    """An inspector lookup protects a used repository from local eviction."""
    wall = [100.0]
    cache = _two_entry_cache(clock=lambda: 10.0, wall_clock=lambda: wall[0])
    reader = PullRequestTitles(lookup=_lookup_returning({}), default_branches=cache)
    wall[0] = 200.0

    reader.record_uses([A_URL])
    await reader.refresh([A_URL])

    wall[0] = 300.0
    cache.remember("example/c", "main")

    _assert_used_default_survives(
        cache,
        message="The inspector read must advance the used repository's recency.",
    )
    assert cache.get("example/c") == "main", "The newest entry must survive."


@pytest.mark.asyncio
async def test_inspector_mixed_hit_and_discovery_preserves_the_used_default() -> None:
    """A request that reuses A while discovering C must not evict A."""
    tick = [10.0]
    wall = [100.0]
    cache = _two_entry_cache(clock=lambda: tick[0], wall_clock=lambda: wall[0])
    reader = PullRequestTitles(
        lookup=_lookup_returning({"example/c": "main"}),
        default_branches=cache,
    )
    tick[0] = 400.0
    wall[0] = 200.0

    reader.record_uses([A_URL])
    await reader.refresh([A_URL])

    _assert_used_default_survives(
        cache,
        message=(
            "A default reused by this request must survive the discovery's insertion."
        ),
    )
    assert cache.get("example/c") == "main", "The discovered default must be cached."
    assert cache.facts()["example/c"] == SharedDefaultBranchFact(
        "main", 200.0, 200.0
    ), "The discovery must be observed at the lookup's wall-clock time."

    tick[0] = 620.0
    facts = cache.facts()
    assert "example/a" not in facts, (
        "The earlier observation must expire at its original TTL."
    )
    assert facts["example/c"] == SharedDefaultBranchFact("main", 200.0, 200.0), (
        "The discovery must remain fresh within its own TTL."
    )
