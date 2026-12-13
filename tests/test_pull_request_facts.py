"""Verify catalogue status merges honestly with cached GitHub PR facts."""

import pytest

from ishiban.domain import (
    PullRequest,
    merge_pull_request_facts,
    retain_pull_request_facts,
)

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


@pytest.mark.parametrize(
    ("catalogue_status", "cached_default", "supplied_default", "expected"),
    [
        (
            "merged",
            "release",
            "main",
            PullRequest(
                url=PR_URL,
                status="merged",
                title="Cached title",
                default_branch_name="main",
            ),
        ),
        (
            "merged",
            "release",
            None,
            PullRequest(
                url=PR_URL,
                status="merged",
                title="Cached title",
                default_branch_name="release",
            ),
        ),
        (
            "open",
            None,
            "main",
            PullRequest(
                url=PR_URL,
                status="open",
                title="Cached title",
                default_branch_name="main",
            ),
        ),
    ],
    ids=["terminal-refreshes-default", "terminal-keeps-default", "backfills-default"],
)
def test_merge_cached_facts_respects_status_and_default_precedence(
    catalogue_status: str,
    cached_default: str | None,
    supplied_default: str | None,
    *,
    expected: PullRequest,
) -> None:
    """Cached titles survive while status and default precedence stay stable."""
    merged = merge_pull_request_facts(
        PR_URL,
        catalogue_status,
        _cached(default_branch=cached_default),
        supplied_default,
    )

    assert merged == expected, (
        "Merging must preserve cached facts and apply the documented precedence."
    )


def test_merge_active_status_applies_a_newer_supplied_default() -> None:
    """A supplied repository default refreshes an active cached value."""
    cached = _cached(default_branch="main")

    merged = merge_pull_request_facts(PR_URL, "open", cached, "develop")

    assert merged == PullRequest(
        url=PR_URL,
        status="open",
        title="Cached title",
        default_branch_name="develop",
    ), "The supplied repository default must replace a stale cached value."


def test_retain_pull_request_facts_restores_omitted_fields() -> None:
    """A refresh that omits branch facts retains the same PR's values."""
    current = PullRequest(url=PR_URL, status="merged", title="Cached title")
    previous = PullRequest(
        url=PR_URL,
        status="open",
        title="Cached title",
        base_ref_name="feat/base",
        default_branch_name="main",
    )

    retained = retain_pull_request_facts(current, previous)

    assert retained == PullRequest(
        url=PR_URL,
        status="merged",
        title="Cached title",
        base_ref_name="feat/base",
        default_branch_name="main",
    ), "Omitted base and default facts must be restored."


def test_retain_pull_request_facts_prefers_supplied_fields() -> None:
    """Supplied branch facts replace earlier cached values."""
    current = PullRequest(
        url=PR_URL,
        status="open",
        title="Cached title",
        base_ref_name="next",
        default_branch_name="develop",
    )
    previous = PullRequest(
        url=PR_URL,
        status="open",
        title="Cached title",
        base_ref_name="old",
        default_branch_name="main",
    )

    assert retain_pull_request_facts(current, previous) == current, (
        "The current refresh must remain authoritative for supplied fields."
    )


def test_retain_pull_request_facts_rejects_a_different_url() -> None:
    """Facts from a different PR URL are never inherited."""
    other_url = "https://github.com/example/project/pull/2"
    current = PullRequest(url=PR_URL, status="merged", title="Cached title")
    previous = PullRequest(
        url=other_url,
        status="open",
        title="Other title",
        base_ref_name="feat/base",
        default_branch_name="main",
    )

    assert retain_pull_request_facts(current, previous) == current, (
        "A different PR URL must not supply retained branch facts."
    )
