"""Verify shared default-branch seeding and use semantics."""

from test_default_branch_cache import PR_ONE

from ishiban.default_branch_cache import (
    DefaultBranchCache,
    SharedDefaultBranchFact,
    resolve_default_branch,
)


def test_cache_seed_preserves_ttl_and_adopts_newer_observations() -> None:
    """Seeding keeps the remaining TTL, adopts newer facts and ignores older."""
    monotonic = [10.0]
    wall = [1000.0]
    cache = DefaultBranchCache(
        clock=lambda: monotonic[0],
        wall_clock=lambda: wall[0],
        ttl_seconds=60.0,
        capacity=2,
    )

    cache.seed("Example/One", SharedDefaultBranchFact("main", 1000.0, 1000.0))
    assert cache.get("example/one") == "main", (
        "A seeded repository must be available under a normalized key."
    )
    wall[0] = 1005.0
    cache.seed("example/one", SharedDefaultBranchFact("master", 1005.0, 1005.0))
    assert cache.get("example/one") == "master", (
        "A newer shared observation must replace an older local value."
    )
    cache.seed("example/one", SharedDefaultBranchFact("other", 1000.0, 1000.0))
    cache.seed("example/one", SharedDefaultBranchFact("stale", 900.0, 900.0))
    assert cache.get("example/one") == "master", (
        "Older shared observations must not replace the newer value."
    )

    monotonic[0] = 40.0
    wall[0] = 1030.0
    cache.seed("example/two", SharedDefaultBranchFact("develop", 1000.0, 1000.0))
    expected = {
        "example/one": SharedDefaultBranchFact("master", 1005.0, 1005.0),
        "example/two": SharedDefaultBranchFact("develop", 1000.0, 1000.0),
    }
    assert cache.facts() == expected, (
        "Fresh facts must retain their shared observation and use times."
    )

    monotonic[0] = 71.0
    wall[0] = 1101.0
    assert not cache.facts(), "Facts must expire on their remaining TTL."
    cache.seed("example/one", SharedDefaultBranchFact("stale", 900.0, 900.0))
    assert cache.get("example/one") is None, (
        "A stale persisted fact must not seed an empty cache."
    )


def test_seed_rejects_an_observation_at_the_ttl_boundary() -> None:
    """A write at the cutoff is stored but has no remaining lifetime to seed."""
    cache = DefaultBranchCache(clock=lambda: 0.0, wall_clock=lambda: 5000.0)

    cache.seed("example/a", SharedDefaultBranchFact("main", 1400.0, 1400.0))
    assert not cache.facts(), (
        "An observation exactly one TTL old must not seed the local cache."
    )

    cache.seed(
        "example/a",
        SharedDefaultBranchFact("main", 1400.0000000000002, 1400.0000000000002),
    )
    assert not cache.facts(), (
        "Rounding to zero remaining lifetime must also be rejected."
    )

    cache.seed("example/a", SharedDefaultBranchFact("main", 1401.0, 1401.0))
    assert cache.facts()["example/a"] == SharedDefaultBranchFact(
        "main", 1401.0, 1401.0
    ), "A nearby fresher observation must seed with its original times."


def test_cache_seed_merges_shared_use_order() -> None:
    """Adopting a newer shared fact moves its entry to the shared use order."""
    cache = DefaultBranchCache(
        clock=lambda: 10.0,
        wall_clock=lambda: 100.0,
        ttl_seconds=60.0,
        capacity=2,
    )
    cache.seed("a", SharedDefaultBranchFact("main", 99.0, 99.0))
    cache.seed("b", SharedDefaultBranchFact("main", 99.0, 99.0))

    cache.seed("a", SharedDefaultBranchFact("develop", 99.5, 99.5))
    cache.remember("c", "main")

    assert cache.get("a") == "develop", (
        "The more recently used shared entry must survive eviction."
    )
    assert cache.get("b") is None, (
        "The least recently used shared entry must be evicted first."
    )
    assert cache.get("c") == "main", "The newly remembered entry must survive."


def _merge_cache(wall: list[float], *, ttl_seconds: float = 60.0) -> DefaultBranchCache:
    """Return a two-entry cache driven by one mutable wall reading.

    Returns
    -------
    DefaultBranchCache
        Cache for merged-recency tests.
    """
    return DefaultBranchCache(
        clock=lambda: 10.0,
        wall_clock=lambda: wall[0],
        ttl_seconds=ttl_seconds,
        capacity=2,
    )


def test_cache_seed_merges_mixed_local_and_shared_recency() -> None:
    """Shared facts cannot outrank newer local uses, including on reseed."""
    wall = [300.0]
    cache = _merge_cache(wall)
    cache.remember("local", "main")

    cache.seed("shared", SharedDefaultBranchFact("develop", 300.0, 200.0))
    cache.remember("newer", "main")

    assert cache.get("local") == "main", (
        "The more recently used local entry must survive merged eviction."
    )
    assert cache.get("shared") is None, (
        "The older shared use must be evicted before the newer local use."
    )
    assert cache.get("newer") == "main", "The newest local use must survive."

    wall = [100.0]
    reseeded = _merge_cache(wall, ttl_seconds=600.0)
    reseeded.seed("a", SharedDefaultBranchFact("main", 100.0, 100.0))
    reseeded.seed("b", SharedDefaultBranchFact("main", 100.0, 100.0))
    reseeded.seed("a", SharedDefaultBranchFact("main", 100.0, 150.0))
    assert reseeded.facts()["a"] == SharedDefaultBranchFact("main", 100.0, 150.0), (
        "The reseed must merge the later use without changing the observation."
    )

    reseeded.remember("c", "main")
    assert reseeded.get("a") == "main", (
        "A later shared use must protect the existing entry from eviction."
    )
    assert reseeded.get("b") is None, "The least recently used entry must be evicted."
    assert reseeded.get("c") == "main", "The newest entry must survive."
    assert reseeded.facts()["a"] == SharedDefaultBranchFact("main", 100.0, 150.0), (
        "Eviction must not extend the retained observation or use time."
    )


def test_resolution_is_read_only_and_rejects_an_expired_snapshot() -> None:
    """Resolution records no use and never returns an expired cache value."""
    monotonic = [0.0]
    wall = [100.0]
    cache = DefaultBranchCache(
        clock=lambda: monotonic[0],
        wall_clock=lambda: wall[0],
        ttl_seconds=60.0,
    )
    cache.remember("example/project", "main")
    wall[0] = 200.0

    assert resolve_default_branch(PR_ONE, {}, cache) == "main", (
        "The fresh cached default must be reused."
    )
    assert cache.facts()["example/project"] == SharedDefaultBranchFact(
        "main", 100.0, 100.0
    ), "Resolution must not record a cache use."

    monotonic[0] = 61.0
    assert resolve_default_branch(PR_ONE, {}, cache) is None, (
        "An expired cache default must not leak from the query snapshot."
    )
    assert (
        resolve_default_branch(
            PR_ONE, {}, cache, known_defaults={"example/project": "discovered"}
        )
        == "discovered"
    ), "A default discovered in the same lookup remains authoritative."
