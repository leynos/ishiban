"""Verify primary-PR target classification and retention policy."""

import pytest

from ishiban import primary_pr
from ishiban.domain import PullRequest, PullRequestStackFacts

PR_LOWER = "https://github.com/example/project/pull/10"
PR_UPPER = "https://github.com/example/project/pull/11"
PR_FIRST_TERMINAL = "https://github.com/example/project/pull/12"
PR_CACHED_TERMINAL = "https://github.com/example/project/pull/13"


def _make_pr(
    url: str,
    status: str = "open",
    *,
    base_ref: str | None = "main",
    default_branch: str | None = "main",
) -> PullRequest:
    """Construct a typed pull-request association for target-branch tests.

    Returns
    -------
    PullRequest
        Pull request carrying the supplied lifecycle and branch facts.
    """
    return PullRequest(
        url=url,
        status=status,
        title="Work",
        base_ref_name=base_ref,
        default_branch_name=default_branch,
    )


def _make_stack(
    *,
    lower_cross_repo: bool = False,
) -> dict[str, PullRequestStackFacts]:
    """Build two-PR stack metadata where PR_UPPER targets PR_LOWER's head.

    Returns
    -------
    dict[str, PullRequestStackFacts]
        Stack metadata keyed by ``PR_LOWER`` and ``PR_UPPER``.
    """
    return {
        PR_LOWER: PullRequestStackFacts(
            repository="example/project",
            base_ref_name="main",
            head_ref_name="feat/base",
            is_same_repository=not lower_cross_repo,
            merged_at_epoch=None,
        ),
        PR_UPPER: PullRequestStackFacts(
            repository="example/project",
            base_ref_name="feat/base",
            head_ref_name="feat/dependent",
            is_same_repository=True,
            merged_at_epoch=None,
        ),
    }


@pytest.mark.parametrize(
    ("previous", "current", "has_pull_requests", "expected"),
    [
        pytest.param(
            primary_pr.RetainedPrTarget(
                url=PR_LOWER,
                base_ref_name="feat/base",
                default_branch_name="main",
                targets_non_default_branch=True,
            ),
            primary_pr.PrimaryPrTarget(url=PR_LOWER),
            True,
            primary_pr.PrimaryPrTarget(
                url=PR_LOWER,
                base_ref_name="feat/base",
                default_branch_name="main",
                targets_non_default_branch=True,
            ),
            id="same-terminal-pr",
        ),
        pytest.param(
            primary_pr.RetainedPrTarget(url=PR_LOWER, base_ref_name="feat/base"),
            primary_pr.PrimaryPrTarget(url=PR_LOWER, default_branch_name="master"),
            True,
            primary_pr.PrimaryPrTarget(
                url=PR_LOWER,
                base_ref_name="feat/base",
                default_branch_name="master",
                targets_non_default_branch=True,
            ),
            id="refreshed-default",
        ),
        pytest.param(
            primary_pr.RetainedPrTarget(
                url=PR_UPPER,
                base_ref_name="feat/base",
                default_branch_name="main",
                targets_non_default_branch=True,
            ),
            primary_pr.PrimaryPrTarget(
                url=PR_LOWER,
                base_ref_name="main",
                default_branch_name="main",
            ),
            True,
            primary_pr.PrimaryPrTarget(
                url=PR_LOWER,
                base_ref_name="main",
                default_branch_name="main",
            ),
            id="changed-primary",
        ),
        pytest.param(
            primary_pr.RetainedPrTarget(
                url=PR_LOWER,
                base_ref_name="feat/base",
                default_branch_name="main",
                targets_non_default_branch=True,
            ),
            primary_pr.PrimaryPrTarget(url=PR_LOWER),
            False,
            primary_pr.PrimaryPrTarget(url=PR_LOWER),
            id="no-associated-prs",
        ),
    ],
)
def test_retain_primary_target_applies_the_domain_policy(
    previous: primary_pr.RetainedPrTarget,
    current: primary_pr.PrimaryPrTarget,
    *,
    has_pull_requests: bool,
    expected: primary_pr.PrimaryPrTarget,
) -> None:
    """Retention, reclassification and identity follow the pure policy."""
    retained = primary_pr.retain_primary_pr_target(
        previous, current, has_pull_requests=has_pull_requests
    )

    assert retained == expected, (
        "The retained target must match the current or previous facts exactly."
    )


@pytest.mark.parametrize(
    ("base_ref", "default_branch", "expected"),
    [
        (None, None, False),
        ("", "main", False),
        ("   ", "main", False),
        ("main", None, False),
        ("main", "main", False),
        ("feature/stack-base", None, True),
        ("feature/stack-base", "main", True),
        ("master", "master", False),
        ("main", "master", True),
        ("release/1.0", "develop", True),
    ],
)
def test_primary_pr_target_respects_default_branch_and_main_fallback(
    base_ref: str | None,
    default_branch: str | None,
    *,
    expected: bool,
) -> None:
    """Explicit base refs compare against the repository default or main."""
    decision = primary_pr.classify_primary_pr_target([
        _make_pr(PR_LOWER, base_ref=base_ref, default_branch=default_branch)
    ])

    assert decision.targets_non_default_branch is expected, (
        "Primary PR target classification must honour default branch and never "
        "fabricate a non-default target from an absent base ref."
    )


@pytest.mark.parametrize("fact_base", [None, "main"])
def test_restore_primary_target_reclassifies_existing_base_with_restored_default(
    fact_base: str | None,
) -> None:
    """A restored default corrects classification even when base is already known."""
    target = primary_pr.PrimaryPrTarget(
        url=PR_LOWER,
        base_ref_name="main",
        default_branch_name=None,
        targets_non_default_branch=False,
    )
    fact = _make_pr(PR_LOWER, base_ref=fact_base, default_branch="master")

    restored = primary_pr.restore_primary_target(target, fact)

    assert restored.default_branch_name == "master", (
        "The primary fact must fill the missing repository default branch."
    )
    assert restored.base_ref_name == "main", "The selected base must remain intact."
    assert restored.targets_non_default_branch is True, (
        "A main base differs from the restored master default."
    )


def test_restore_primary_target_keeps_complete_explicit_target() -> None:
    """A complete selected target remains authoritative over persisted facts."""
    target = primary_pr.PrimaryPrTarget(
        url=PR_LOWER,
        base_ref_name="main",
        default_branch_name="master",
        targets_non_default_branch=False,
    )
    fact = _make_pr(PR_LOWER, base_ref="feature", default_branch="develop")

    assert primary_pr.restore_primary_target(target, fact) == target, (
        "A complete explicit target must retain its supplied classification."
    )


def test_stacked_primary_pr_selects_stack_tip_regardless_of_order() -> None:
    """A dependent PR targeting a prerequisite branch determines the tile cue."""
    lower = _make_pr(PR_LOWER)
    upper = _make_pr(PR_UPPER, "draft", base_ref="feat/base")
    stack = _make_stack()

    for ordering in ([lower, upper], [upper, lower]):
        selected = primary_pr.select_primary_pr(ordering, stack)
        decision = primary_pr.classify_primary_pr_target(ordering, stack)
        assert selected == upper, "The dependent stack tip must be the primary PR."
        assert decision.targets_non_default_branch is True, (
            "A stack tip targeting a prerequisite branch is a non-default target."
        )
        assert decision.base_ref_name == "feat/base", (
            "The recorded base ref must come from the selected stack tip."
        )


def test_active_pr_targeting_default_wins_over_merged_prerequisite() -> None:
    """A merged prerequisite targeting a feature branch does not flag an active PR."""
    merged_prereq = _make_pr(PR_LOWER, "merged", base_ref="feat/old-stack")
    active_main = _make_pr(PR_UPPER)

    decision = primary_pr.classify_primary_pr_target([merged_prereq, active_main])

    assert decision.targets_non_default_branch is False, (
        "An active PR targeting the default branch must take precedence over a "
        "merged prerequisite."
    )
    assert decision.base_ref_name == "main", (
        "Active PR metadata must supply the recorded base ref."
    )


def test_cross_repository_pr_does_not_create_stack_edge() -> None:
    """Forked branch names matching another PR must not establish a stack edge."""
    lower = _make_pr(PR_LOWER)
    fork_pr = _make_pr(PR_UPPER, base_ref="feat/base")

    selected = primary_pr.select_primary_pr(
        [lower, fork_pr], _make_stack(lower_cross_repo=True)
    )
    assert selected == lower, (
        "Without a proven non-fork stack edge, deterministic URL tie-break applies."
    )


def test_select_primary_pr_prefers_a_persisted_primary_without_stack_evidence() -> None:
    """A restart without stack facts keeps the previously persisted primary."""
    lower = _make_pr(PR_LOWER)
    upper = _make_pr(PR_UPPER)

    assert (
        primary_pr.select_primary_pr([lower, upper], previous_primary_url=PR_UPPER)
        == upper
    ), "Equal lifecycle evidence must retain the persisted primary."


def test_select_primary_pr_replaces_a_weaker_persisted_primary() -> None:
    """A stronger lifecycle rank replaces a weaker persisted primary."""
    closed = _make_pr(PR_LOWER, "closed")
    merged = _make_pr(PR_UPPER, "merged")

    assert (
        primary_pr.select_primary_pr([closed, merged], previous_primary_url=PR_LOWER)
        == merged
    ), "A closed persisted primary must not outrank a merged PR."


def test_select_primary_pr_keeps_a_primary_with_partial_stack_facts() -> None:
    """Incomplete stack evidence must not discard the persisted primary."""
    lower = _make_pr(PR_LOWER, "merged")
    upper = _make_pr(PR_UPPER, "merged")
    partial_facts = {PR_LOWER: _make_stack()[PR_LOWER]}

    selected = primary_pr.select_primary_pr(
        [lower, upper], partial_facts, previous_primary_url=PR_UPPER
    )

    assert selected == upper, (
        "One PR's facts do not prove the persisted primary is no longer a tip."
    )


def test_select_primary_pr_replaces_a_proven_non_tip_primary() -> None:
    """A proven stack edge replaces a persisted primary that is not a tip."""
    lower = _make_pr(PR_LOWER, "merged")
    upper = _make_pr(PR_UPPER, "merged")

    selected = primary_pr.select_primary_pr(
        [lower, upper], _make_stack(), previous_primary_url=PR_LOWER
    )

    assert selected == upper, (
        "A dependent PR must replace a persisted prerequisite as primary."
    )
