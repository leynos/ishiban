"""Test the rules that match branches and files to one roadmap task."""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from ishiban.roadmap_plans import (
    MAX_TASK_BRANCHES,
    TASK_NUMBER,
    plan_branches,
    plan_filename,
)

_NAMES = st.sampled_from([
    "1-2-3",
    "1.2.3-a",
    "feature/1-2-3-b",
    "roadmap-1-2-3-c",
    "1-2-3-4",
    "1-2-30",
    "1-2-3rd",
    "fix-1-2-3",
])
_MATCHING = {"1-2-3", "1.2.3-a", "feature/1-2-3-b", "roadmap-1-2-3-c"}


@pytest.mark.parametrize(
    ("number", "is_valid"),
    [
        ("1.2.3", True),
        ("4294967295.1.4294967295", True),
        ("1.2.3.4.5.6.7", True),
        ("12345678901.1.1", False),
        ("1.2", False),
        ("1.2.3.4.5.6.7.8", False),
    ],
)
def test_task_numbers_hold_u32_components(number: str, *, is_valid: bool) -> None:
    """Accept every number that a Mapsplice export can hold."""
    assert bool(TASK_NUMBER.fullmatch(number)) is is_valid, number


@given(names=st.lists(_NAMES), has_main=st.booleans())
def test_the_search_is_bounded_ordered_and_ends_at_main(
    names: list[str], *, has_main: bool
) -> None:
    """Neither the order nor the repetition of GitHub's answers changes it."""
    tasks = sorted(_MATCHING & set(names))[:MAX_TASK_BRANCHES]
    expected = (*tasks, "main") if has_main else tuple(tasks)
    assert plan_branches(names, "1.2.3", has_main=has_main) == expected, (
        "Search at most three task branches, then main."
    )


def test_the_first_matching_markdown_file_is_the_plan() -> None:
    """Skip other tasks and other file types, and keep GitHub's order."""
    names = ["1-2-3-4.md", "1-2-3.txt", "1-2-3-b.md", "1-2-3-a.md"]
    assert plan_filename(names, "1.2.3") == "1-2-3-b.md", "Take the first match."
    assert plan_filename(names[:2], "1.2.3") is None, "Neither file is the plan."
