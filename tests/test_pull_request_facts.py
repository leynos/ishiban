"""Verify catalogue status merges honestly with cached GitHub PR facts."""

from ishiban.domain import PullRequest, merge_pull_request_facts

PR_URL = "https://github.com/example/project/pull/1"


def _cached(*, default_branch: str | None = "main") -> PullRequest:
    """Build one cached GitHub fact set with an explicit PR title.

    Returns
    -------
    PullRequest
        Cached active facts carrying a title that merging must preserve.
    """
    return PullRequest(
        url=PR_URL,
        status="open",
        title="Cached title",
        default_branch_name=default_branch,
    )


def test_merge_without_cached_facts_uses_catalogue_status() -> None:
    """A first association keeps the catalogue status and resolved default."""
    merged = merge_pull_request_facts(PR_URL, "open", None, "main")

    assert merged == PullRequest(
        url=PR_URL, status="open", default_branch_name="main"
    ), "An uncached association must not invent a title or lifecycle."


def test_merge_terminal_status_preserves_cached_title_and_default() -> None:
    """A terminal transition replaces status while retaining known facts."""
    merged = merge_pull_request_facts(
        PR_URL, "merged", _cached(default_branch="release"), "main"
    )

    assert merged == PullRequest(
        url=PR_URL,
        status="merged",
        title="Cached title",
        default_branch_name="release",
    ), "A terminal status must preserve the cached title and default branch."


def test_merge_active_status_backfills_missing_default_branch() -> None:
    """A resolved repository default fills a gap without changing status."""
    merged = merge_pull_request_facts(
        PR_URL, "open", _cached(default_branch=None), "main"
    )

    assert merged == PullRequest(
        url=PR_URL,
        status="open",
        title="Cached title",
        default_branch_name="main",
    ), "A newly resolved default branch must backfill cached facts."


def test_merge_active_status_keeps_existing_default_branch() -> None:
    """A cached default branch is not overwritten by a supplied value."""
    cached = _cached(default_branch="main")

    merged = merge_pull_request_facts(PR_URL, "open", cached, "develop")

    assert merged == cached, (
        "Known cached default-branch provenance must remain authoritative."
    )
