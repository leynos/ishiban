"""Resolve a lookup from its start-of-query default-branch snapshot."""

import asyncio

import pytest
from test_pull_requests import PR_URL

from ishiban.default_branch_cache import DefaultBranchCache
from ishiban.github_pr import read_pull_requests
from ishiban.github_transport import GitHubPR, GitHubRepository, GitHubResult


@pytest.mark.asyncio
async def test_lookup_snapshot_survives_an_expiry_during_the_transport() -> None:
    """A default fresh when the query was built still classifies this lookup."""
    tick = [10.0]
    cache = DefaultBranchCache(clock=lambda: tick[0], wall_clock=lambda: 100.0)
    cache.remember("example/project", "main")

    async def transport(
        urls: list[str], *, known_defaults: dict[str, str] | None = None
    ) -> tuple[GitHubResult, int]:
        """Expire the cache while returning one PR record.

        Returns
        -------
        tuple of GitHubResult and int
            One PR record and a successful exit status.
        """
        _ = urls, known_defaults
        await asyncio.sleep(0)
        tick[0] = 4000.0
        return GitHubResult(
            data={
                "p0": GitHubRepository(
                    pull_request=GitHubPR(
                        title="Work",
                        state="OPEN",
                        is_draft=False,
                        base_ref_name="release/x",
                        head_ref_name="feat",
                        is_cross_repository=False,
                        merged_at=None,
                    )
                )
            }
        ), 0

    lookup = await read_pull_requests(
        [PR_URL], default_branches=cache, transport=transport
    )

    assert lookup.records[PR_URL].default_branch_name == "main", (
        "The lookup-start snapshot must classify the response after expiry."
    )
    assert cache.get("example/project") is None, (
        "Using the snapshot must not extend the cache's observation TTL."
    )
