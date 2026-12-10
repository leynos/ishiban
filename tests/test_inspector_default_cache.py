"""Verify shared default-branch seeding for inspector lookups."""

from ishiban.default_branch_cache import DefaultBranchCache
from ishiban.pull_request_details import PullRequestTitles


def test_shared_defaults_seed_the_inspector_cache() -> None:
    """A shared fact seeds the inspector cache used by its lookups."""
    cache = DefaultBranchCache(clock=lambda: 10.0, wall_clock=lambda: 100.0)
    reader = PullRequestTitles(default_branches=cache)

    reader.seed_defaults({"example/project": ("main", 100.0)})

    assert cache.get("example/project") == "main", (
        "The inspector must reuse a fresh shared repository default."
    )
