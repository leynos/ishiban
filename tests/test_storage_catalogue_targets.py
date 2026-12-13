"""Primary-target persistence across catalogue replacements."""

import typing as typ

import pytest
from test_storage_catalogue import _apply_two_entries, _stacked_entry

from ishiban.domain import CatalogueEntry, PullRequest

if typ.TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("default_branch", "expected_flag"),
    [("main", True), ("release/1.0", False)],
    ids=["non-default-control", "refreshed-default"],
)
async def test_catalogue_reclassifies_retained_facts_with_a_refreshed_default(
    tmp_path: Path,
    *,
    default_branch: str,
    expected_flag: bool,
) -> None:
    """A refreshed repository default reclassifies a retained terminal base."""
    pr_url = "https://github.com/leynos/ishiban/pull/2"
    with_facts = _stacked_entry(
        base_ref_name="release/1.0",
        has_non_default=True,
        default_branch="master",
        pr_url=pr_url,
    )
    refreshed = CatalogueEntry(
        session_id="s1",
        machine_id="m1",
        title="Stacked feature",
        archived=False,
        repo_full_name="leynos/ishiban",
        branch_name="feat/child",
        pull_requests=[
            PullRequest(
                pr_url,
                "merged",
                "Stacked work",
                default_branch_name=default_branch,
            )
        ],
        stage="merged",
        stage_reason="All associated PRs are merged.",
        primary_pr_url=pr_url,
        primary_pr_default_branch=default_branch,
    )

    session = await _apply_two_entries(tmp_path, with_facts, refreshed)

    assert session["primaryPrBaseRef"] == "release/1.0", (
        "The terminal base ref must survive the restart."
    )
    assert session["primaryPrDefaultBranch"] == default_branch, (
        "The refreshed repository default must replace the retained one."
    )
    assert session["hasNonDefaultPrTarget"] is expected_flag, (
        "The retained base must be reclassified against the refreshed default."
    )


@pytest.mark.asyncio
async def test_catalogue_restores_a_new_primary_target_from_its_own_facts(
    tmp_path: Path,
) -> None:
    """A newly selected primary keeps its own persisted target without enrichment."""
    first_url = "https://github.com/leynos/ishiban/pull/1"
    second_url = "https://github.com/leynos/ishiban/pull/2"
    initial = CatalogueEntry(
        session_id="s1",
        machine_id="m1",
        title="Stacked feature",
        archived=False,
        repo_full_name="leynos/ishiban",
        branch_name="feat/child",
        pull_requests=[
            PullRequest(
                first_url,
                "open",
                "Prerequisite",
                base_ref_name="main",
                default_branch_name="main",
            ),
            PullRequest(
                second_url,
                "open",
                "Dependent",
                base_ref_name="release/x",
                default_branch_name="main",
            ),
        ],
        stage="unclassified",
        stage_reason="Multiple active PR associations.",
        primary_pr_url=first_url,
        primary_pr_base_ref="main",
        primary_pr_default_branch="main",
        has_non_default_pr_target=False,
    )
    reselected = CatalogueEntry(
        session_id="s1",
        machine_id="m1",
        title="Stacked feature",
        archived=False,
        repo_full_name="leynos/ishiban",
        branch_name="feat/child",
        pull_requests=[
            PullRequest(first_url, "closed", "Prerequisite"),
            PullRequest(second_url, "merged", "Dependent"),
        ],
        stage="merged",
        stage_reason="All associated PRs are merged.",
        primary_pr_url=second_url,
    )

    session = await _apply_two_entries(tmp_path, initial, reselected)

    assert session["primaryPrUrl"] == second_url, (
        "The changed association must select the second PR as primary."
    )
    assert session["primaryPrBaseRef"] == "release/x", (
        "The new primary must recover its own persisted base ref."
    )
    assert session["primaryPrDefaultBranch"] == "main", (
        "The new primary must recover its own persisted default branch."
    )
    assert session["hasNonDefaultPrTarget"] is True, (
        "The recovered base must be classified against the persisted default."
    )
