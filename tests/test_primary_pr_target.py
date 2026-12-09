"""Verify primary-PR target classification and collector reconciliation."""

import operator
import typing as typ

import hypothesis as hyp
import pytest
from hypothesis import strategies as st
from test_pull_requests import RecordingStore

from ishiban.collector import Collector
from ishiban.domain import PullRequest
from ishiban.lody import GitHubStackFacts
from ishiban.protocol import Catalogue, RawPR, RawSession
from ishiban.workflow import classify_primary_pr_target, select_primary_pr

if typ.TYPE_CHECKING:
    from ishiban.storage import Store

PR_LOWER = "https://github.com/example/project/pull/10"
PR_UPPER = "https://github.com/example/project/pull/11"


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
) -> dict[str, GitHubStackFacts]:
    """Build two-PR stack metadata where PR_UPPER targets PR_LOWER's head.

    Returns
    -------
    dict[str, GitHubStackFacts]
        Stack metadata keyed by ``PR_LOWER`` and ``PR_UPPER``.
    """
    return {
        PR_LOWER: GitHubStackFacts(
            base_ref_name="main",
            head_ref_name="feat/base",
            is_cross_repository=lower_cross_repo,
            merged_at=None,
        ),
        PR_UPPER: GitHubStackFacts(
            base_ref_name="feat/base",
            head_ref_name="feat/dependent",
            is_cross_repository=False,
            merged_at=None,
        ),
    }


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
    decision = classify_primary_pr_target([
        _make_pr(PR_LOWER, base_ref=base_ref, default_branch=default_branch)
    ])

    assert decision.targets_non_default_branch is expected, (
        "Primary PR target classification must honour default branch and never "
        "fabricate a non-default target from an absent base ref."
    )


def test_stacked_primary_pr_selects_stack_tip_regardless_of_order() -> None:
    """A dependent PR targeting a prerequisite branch determines the tile cue."""
    lower = _make_pr(PR_LOWER)
    upper = _make_pr(PR_UPPER, "draft", base_ref="feat/base")
    stack = _make_stack()

    for ordering in ([lower, upper], [upper, lower]):
        selected = select_primary_pr(ordering, stack)
        decision = classify_primary_pr_target(ordering, stack)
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

    decision = classify_primary_pr_target([merged_prereq, active_main])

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

    selected = select_primary_pr([lower, fork_pr], _make_stack(lower_cross_repo=True))
    assert selected == lower, (
        "Without a proven non-fork stack edge, deterministic URL tie-break applies."
    )


@pytest.mark.asyncio
async def test_collector_reconcile_persists_primary_pr_target_and_terminal_facts() -> (
    None
):
    """Collector persists primary PR target facts across terminal exits."""
    store = RecordingStore()
    collector = Collector(typ.cast("Store", store), "workspace", github=False)
    collector.pr_cache[PR_LOWER] = _make_pr(PR_LOWER)
    collector.pr_cache[PR_UPPER] = _make_pr(PR_UPPER, "draft", base_ref="feat/base")
    collector.pr_stack_cache.update(_make_stack())

    await collector.reconcile(
        Catalogue(
            ok=True,
            workspace_id="workspace",
            sessions=[
                RawSession(
                    id="stacked-session",
                    pull_requests=[
                        RawPR(url=PR_LOWER, status="open"),
                        RawPR(url=PR_UPPER, status="draft"),
                    ],
                ),
                RawSession(
                    id="merged-stacked-session",
                    pull_requests=[RawPR(url=PR_UPPER, status="merged")],
                ),
            ],
        )
    )

    by_id = {entry.session_id: entry for entry in store.entries}
    stacked = by_id["stacked-session"]
    assert stacked.has_non_default_pr_target is True, (
        "Collector must record non-default primary PR targets on the entry."
    )
    assert stacked.primary_pr_base_ref == "feat/base", (
        "Collector must record the primary PR's base branch."
    )
    assert stacked.primary_pr_default_branch == "main", (
        "Collector must record the repository's default branch."
    )

    merged = by_id["merged-stacked-session"]
    assert merged.pull_requests[0].base_ref_name == "feat/base", (
        "Terminal transition must preserve cached base branch metadata."
    )
    assert merged.has_non_default_pr_target is True, (
        "Preserved terminal base branch facts remain consistent with primary target."
    )


_BRANCH_NAMES = st.one_of(
    st.none(),
    st.sampled_from(["", " ", "main", "master", "develop", "feat/a", "feat/b"]),
)
_STATUSES = st.sampled_from(["draft", "open", "merged", "closed", "unknown"])


@hyp.given(
    prs=st.lists(
        st.tuples(
            st.integers(min_value=1, max_value=50),
            _STATUSES,
            _BRANCH_NAMES,
            _BRANCH_NAMES,
        ),
        max_size=5,
        unique_by=operator.itemgetter(0),
    )
)
def test_primary_pr_target_is_order_independent_and_honest(
    prs: list[tuple[int, str, str | None, str | None]],
) -> None:
    """Catalogue order never changes primary PR target classification."""
    records = [
        _make_pr(
            f"https://github.com/example/project/pull/{number}",
            status,
            base_ref=base_ref,
            default_branch=default_branch,
        )
        for number, status, base_ref, default_branch in prs
    ]
    forward = classify_primary_pr_target(records)
    backward = classify_primary_pr_target(list(reversed(records)))

    assert forward == backward, (
        "Primary PR target classification must be independent of catalogue order."
    )
    if forward.base_ref_name is None:
        assert forward.targets_non_default_branch is False, (
            "An absent base ref must never produce a non-default target indicator."
        )
    else:
        expected_default = forward.default_branch_name or "main"
        assert forward.targets_non_default_branch is (
            forward.base_ref_name != expected_default
        ), "Target comparison must check the base ref against default or main."
