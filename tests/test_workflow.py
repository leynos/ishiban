"""Workflow classification uses explicit PR evidence, never agent activity."""

import hypothesis as hyp
import pytest
from hypothesis import strategies as st

from ishiban.domain import PullRequest
from ishiban.workflow import classify


@pytest.mark.parametrize(
    ("title", "status", "expected"),
    [
        ("Plan: implement observer", "draft", "ready"),
        ("Plan:implement observer", "draft", "ready"),
        ("Plan: implement observer", "open", "ready"),
        ("Implement observer", "draft", "building"),
        ("Implement observer", "open", "refine"),
        (None, "draft", "unclassified"),
        (None, "merged", "merged"),
        (None, "closed", "closed"),
    ],
)
def test_explicit_pr_evidence_defines_stage(
    title: str | None, status: str, expected: str
) -> None:
    """The product's PR convention is independent of session activity."""
    pr = PullRequest(
        url="https://github.com/leynos/ishiban/pull/1", status=status, title=title
    )
    assert classify([pr]).stage == expected, (
        "Classification must follow explicit PR title and lifecycle evidence."
    )


def test_confirmed_no_pr_is_planning() -> None:
    """An explicit empty catalogue association admits the Planning stage."""
    assert classify([]).stage == "planning", (
        "A confirmed empty PR association means Planning."
    )


def test_multiple_draft_prs_remain_unclassified() -> None:
    """Multiple draft PRs without a ready-for-review PR stay unclassified."""
    prs = [
        PullRequest(
            url=f"https://github.com/leynos/ishiban/pull/{n}",
            status="draft",
            title="Build",
        )
        for n in (1, 2)
    ]
    assert classify(prs).stage == "unclassified", (
        "Multiple draft PR associations cannot choose an arbitrary workflow stage."
    )


@pytest.mark.parametrize("has_unknown_history", [False, True])
def test_multiple_active_prs_with_non_plan_open_pr_classify_as_refine(
    *, has_unknown_history: bool
) -> None:
    """A confirmed open PR among active drafts establishes Refine despite history."""
    prs = [
        PullRequest(
            url="https://github.com/leynos/theoremc/pull/258",
            status="draft",
            title="Implement phase 1",
        ),
        PullRequest(
            url="https://github.com/leynos/theoremc/pull/310",
            status="draft",
            title="Implement phase 2",
        ),
        PullRequest(
            url="https://github.com/leynos/theoremc/pull/311",
            status="open",
            title="Refine theorem checker",
        ),
    ]
    if has_unknown_history:
        prs.append(
            PullRequest(
                url="https://github.com/leynos/theoremc/pull/312",
                status="unknown",
                title=None,
            )
        )
    assert classify(prs).stage == "refine", (
        "Multiple known active PRs with a non-plan open PR justify Refine, "
        "regardless of unrelated unknown history."
    )


@pytest.mark.parametrize(
    ("open_title", "expected"),
    [
        ("Plan: coordinate stack", "unclassified"),
        (None, "unclassified"),
        ("Ship non-plan fix", "refine"),
    ],
)
def test_multiple_active_prs_require_confirmed_non_plan_open_title(
    open_title: str | None, expected: str
) -> None:
    """Plan-prefixed or untitled open PRs in a multi-PR set do not force Refine."""
    prs = [
        PullRequest(
            url="https://github.com/leynos/ishiban/pull/1",
            status="draft",
            title="Build part 1",
        ),
        PullRequest(
            url="https://github.com/leynos/ishiban/pull/2",
            status="open",
            title=open_title,
        ),
    ]
    assert classify(prs).stage == expected, (
        "Only a confirmed non-plan open PR promotes multiple active PRs to Refine."
    )


@pytest.mark.parametrize("untitled_status", ["open", "draft"])
@pytest.mark.parametrize("reverse_order", [False, True])
def test_confirmed_non_plan_open_survives_an_untitled_active_pr(
    untitled_status: str, *, reverse_order: bool
) -> None:
    """A second active PR without a title cannot hide confirmed Refine evidence."""
    prs = [
        PullRequest(
            url="https://github.com/leynos/ishiban/pull/1", status=untitled_status
        ),
        PullRequest(
            url="https://github.com/leynos/ishiban/pull/2",
            status="open",
            title="Review implementation",
        ),
    ]
    if reverse_order:
        prs.reverse()
    assert classify(prs).stage == "refine", (
        "The known non-plan open PR establishes Refine in either order."
    )


def test_old_merged_pr_does_not_hide_the_live_association() -> None:
    """A historical merged PR does not override a unique current draft."""
    prs = [
        PullRequest(url="a", status="merged"),
        PullRequest(url="b", status="draft", title="Build"),
    ]
    assert classify(prs).stage == "building", (
        "A historical merged PR must not override the current draft."
    )


@pytest.mark.parametrize(
    ("statuses", "expected"),
    [
        (("merged", "closed"), "merged"),
        (("closed", "merged"), "merged"),
        (("closed", "closed", "merged"), "merged"),
        (("merged", "merged", "merged"), "merged"),
        (("closed", "closed", "closed"), "closed"),
    ],
)
def test_terminal_prs_classify_as_merged_when_any_pr_merged(
    statuses: tuple[str, ...], expected: str
) -> None:
    """Terminal associations classify as merged if any PR merged, else closed."""
    prs = [
        PullRequest(
            url=f"https://github.com/leynos/ishiban/pull/{number}", status=status
        )
        for number, status in enumerate(statuses, start=1)
    ]
    assert classify(prs).stage == expected, (
        "Terminal PR sets with at least one merged PR must classify as merged."
    )


@pytest.mark.parametrize("status", ["draft", "open", "merged", "closed"])
def test_unknown_association_prevents_a_definite_stage(status: str) -> None:
    """An unknown association prevents guessing either an active or terminal stage."""
    prs = [
        PullRequest(
            url="https://github.com/leynos/ishiban/pull/1", status=status, title="Build"
        ),
        PullRequest(url="", status="unknown"),
    ]
    assert classify(prs).stage == "unclassified", (
        "Unknown lifecycle evidence cannot justify a definite workflow stage."
    )


_PR_STRATEGY = st.lists(
    st.tuples(
        st.sampled_from(["draft", "open", "merged", "closed", "unknown"]),
        st.sampled_from([None, "Plan: spec", "Build feature", "Refine API"]),
    ),
    max_size=5,
)


@hyp.given(items=_PR_STRATEGY)
def test_classify_is_order_independent(
    items: list[tuple[str, str | None]],
) -> None:
    """Catalogue order never changes workflow stage classification."""
    prs = [
        PullRequest(
            url=f"https://github.com/leynos/ishiban/pull/{index}",
            status=status,
            title=title,
        )
        for index, (status, title) in enumerate(items, start=1)
    ]
    forward = classify(prs)
    backward = classify(list(reversed(prs)))
    assert forward == backward, (
        "Workflow stage classification must not depend on PR ordering."
    )
