"""Inject the GitHub transport at the collector boundary."""

import asyncio
import typing as typ

import pytest
from test_pull_requests import PR_URL, RecordingStore, make_catalogue

from ishiban.collector import Collector, CollectorOptions
from ishiban.default_branch_cache import DefaultBranchCache
from ishiban.github_transport import (
    GitHubDefaultBranchRef,
    GitHubPR,
    GitHubRepository,
    GitHubResult,
)

if typ.TYPE_CHECKING:
    from cmd_mox import CmdMox

    from ishiban.storage import Store


@pytest.mark.asyncio
async def test_collector_applies_discovered_default_branch_to_injected_cache(
    cmd_mox: CmdMox,
) -> None:
    """The collector accepts an injected transport and shared cache."""
    gh = cmd_mox.spy("gh")
    cache = DefaultBranchCache()

    async def transport(
        urls: list[str], *, known_defaults: dict[str, str] | None = None
    ) -> tuple[GitHubResult, int]:
        """Return one repository default and PR record.

        Returns
        -------
        tuple of GitHubResult and int
            One enriched repository and a successful exit status.
        """
        _ = urls, known_defaults
        await asyncio.sleep(0)
        return GitHubResult(
            data={
                "p0": GitHubRepository(
                    default_branch_ref=GitHubDefaultBranchRef(name="main"),
                    pull_request=GitHubPR(
                        title="Stacked work",
                        state="OPEN",
                        is_draft=False,
                        base_ref_name="feat/parent",
                        head_ref_name="feat/child",
                        is_cross_repository=False,
                        merged_at=None,
                    ),
                )
            }
        ), 0

    collector = Collector.primary(
        typ.cast("Store", RecordingStore()),
        "workspace",
        options=CollectorOptions(
            default_branches=cache,
            github_transport=transport,
        ),
    )

    await collector._enrich_prs(make_catalogue([PR_URL]))

    assert collector.enrichment.pr_cache[PR_URL].default_branch_name == "main", (
        "Enrichment must attach the repository default branch to PR facts."
    )
    assert cache.get("example/project") == "main", (
        "The collector must apply discovered defaults to its injected cache."
    )
    assert not gh.invocations, "The injected transport must not spawn gh."
