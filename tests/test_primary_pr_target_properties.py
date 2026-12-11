"""Property tests for primary pull-request selection and target honesty."""

import operator

import hypothesis as hyp
from hypothesis import strategies as st
from test_primary_pr_target import PR_LOWER, PR_UPPER, _make_pr

from ishiban.domain import PullRequest, PullRequestStackFacts
from ishiban.primary_pr import classify_primary_pr_target, select_primary_pr

_BRANCH_NAMES = st.one_of(
    st.none(),
    st.sampled_from(["", " ", "main", "master", "develop", "feat/a", "feat/b"]),
)
_STATUSES = st.sampled_from(["draft", "open", "merged", "closed", "unknown"])
_STACK_BRANCHES = st.one_of(
    st.none(), st.sampled_from(["", "main", "feat/a", "feat/b", "feat/c"])
)
_STACK_REPOSITORIES = st.one_of(
    st.none(), st.sampled_from(["example/project", "other/project"])
)
_STACK_SAME_REPOSITORY = st.one_of(st.none(), st.booleans())
_MERGE_EPOCHS = st.one_of(
    st.none(),
    st.floats(
        min_value=0,
        max_value=2_000_000_000,
        allow_nan=False,
        allow_infinity=False,
    ),
)


@st.composite
def _pr_graphs(
    draw: st.DrawFn,
) -> tuple[list[PullRequest], dict[str, PullRequestStackFacts]]:
    """Draw PRs with independent domain stack facts.

    Returns
    -------
    tuple of list and dict
        The catalogue PRs and exactly one fact set per PR URL.
    """
    numbers = draw(
        st.lists(st.integers(min_value=1, max_value=6), max_size=4, unique=True)
    )
    prs = [
        PullRequest(
            url=f"https://github.com/example/project/pull/{number}",
            status=draw(_STATUSES),
            base_ref_name=draw(_BRANCH_NAMES),
            default_branch_name=draw(_BRANCH_NAMES),
        )
        for number in numbers
    ]
    facts = {
        pr.url: PullRequestStackFacts(
            repository=draw(_STACK_REPOSITORIES),
            base_ref_name=draw(_STACK_BRANCHES),
            head_ref_name=draw(_STACK_BRANCHES),
            is_same_repository=draw(_STACK_SAME_REPOSITORY),
            merged_at_epoch=draw(_MERGE_EPOCHS),
        )
        for pr in prs
    }
    return prs, facts


def _depends_on(
    lower: PullRequest,
    upper: PullRequest,
    facts: dict[str, PullRequestStackFacts],
) -> bool:
    """Report an independent oracle for one same-repository stack edge.

    Returns
    -------
    bool
        ``True`` when ``upper``'s base matches ``lower``'s head in one repo.
    """
    lower_facts = facts[lower.url]
    upper_facts = facts[upper.url]
    is_same_repository = (
        lower_facts.is_same_repository is True
        and upper_facts.is_same_repository is True
    )
    if not is_same_repository:
        return False
    if (
        lower_facts.repository is None
        or lower_facts.repository != upper_facts.repository
    ):
        return False
    return bool(lower_facts.head_ref_name) and (
        lower_facts.head_ref_name == upper_facts.base_ref_name
    )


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
    ),
    data=st.data(),
)
def test_primary_pr_target_is_order_independent_for_permutations(
    prs: list[tuple[int, str, str | None, str | None]],
    data: st.DataObject,
) -> None:
    """Any catalogue permutation preserves primary PR target classification."""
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
    permuted = list(data.draw(st.permutations(records)))
    reordered = classify_primary_pr_target(permuted)

    assert forward == reordered, (
        "Primary PR target classification must be independent of catalogue permutation."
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


@hyp.given(graph=_pr_graphs())
def test_select_primary_pr_prefers_a_stack_tip(
    graph: tuple[list[PullRequest], dict[str, PullRequestStackFacts]],
) -> None:
    """A dependent PR never displaces a stack tip as the primary PR."""
    prs, facts = graph

    selected = select_primary_pr(prs, facts)

    if not prs:
        assert selected is None, "An empty catalogue has no primary PR."
        return
    tips = [
        pr
        for pr in prs
        if not any(
            other.url != pr.url and _depends_on(pr, other, facts) for other in prs
        )
    ]
    assert selected is not None, "A nonempty catalogue must select one PR."
    if tips:
        assert selected in tips, (
            "The selected primary PR must be a stack tip whenever one exists."
        )


@hyp.given(graph=_pr_graphs())
def test_select_primary_pr_is_order_independent_with_stack_facts(
    graph: tuple[list[PullRequest], dict[str, PullRequestStackFacts]],
) -> None:
    """Catalogue order never changes the selected primary PR."""
    prs, facts = graph

    assert select_primary_pr(prs, facts) == select_primary_pr(
        list(reversed(prs)), facts
    ), "Primary PR selection must ignore catalogue order."


@hyp.given(
    first=st.floats(
        min_value=0,
        max_value=1_000_000_000,
        allow_nan=False,
        allow_infinity=False,
    ),
    delta=st.floats(
        min_value=0.001,
        max_value=1_000_000,
        allow_nan=False,
        allow_infinity=False,
    ),
)
def test_select_primary_pr_prefers_the_newer_merged_pr(
    first: float, delta: float
) -> None:
    """Newest valid merge time breaks a lifecycle tie between merged PRs."""
    older = PullRequest(url=PR_LOWER, status="merged")
    newer = PullRequest(url=PR_UPPER, status="merged")
    facts = {
        older.url: PullRequestStackFacts(
            repository="example/project", merged_at_epoch=first
        ),
        newer.url: PullRequestStackFacts(
            repository="example/project", merged_at_epoch=first + delta
        ),
    }

    assert select_primary_pr([older, newer], facts) == newer, (
        "A newer merged PR must outrank an older merged prerequisite."
    )
