"""Feed links open the same Lody thread as the board's inspector link."""

import pytest
from hypothesis import given
from hypothesis import strategies as st
from status_feed_support import RECENT_WRITE, options, session, workspace_snapshot

from ishiban.status_feed import build_status_feed
from ishiban.status_feed.links import resolve_root_id, session_link


@pytest.mark.parametrize(
    ("session_id", "root_id", "slug", "expected"),
    [
        ("s1", "s1", "leynos", "https://lody.ai/leynos/sessions/s1"),
        (
            "child",
            "root",
            "leynos",
            "https://lody.ai/leynos/sessions/root?tab=session%3Achild",
        ),
        ("a/b", "a/b", "leynos", "https://lody.ai/leynos/sessions/a%2Fb"),
        ("child", "..", "leynos", None),
        # Without a distinct web slug the native route identifies the tab itself.
        ("child", "root", "w1", "lody://session/child?workspace=w1"),
        ("child", "root", "Not A Slug", "lody://session/child?workspace=w1"),
        ("..", "root", "w1", None),
    ],
)
def test_session_link(
    session_id: str, root_id: str, slug: str, expected: str | None
) -> None:
    """Web links carry the tab in the query; native links name the session."""
    assert session_link(session_id, root_id, "w1", slug) == expected, (
        "The destination must match the board's canonical Lody link."
    )


@pytest.mark.parametrize(
    ("session_id", "parents", "expected"),
    [
        ("root", {"root": None}, "root"),
        ("leaf", {"root": None, "mid": "root", "leaf": "mid"}, "root"),
        # A parent outside the retained snapshot cannot serve as the route.
        ("orphan", {"orphan": "missing"}, "orphan"),
        ("b", {"a": "b", "b": "a"}, "a"),
        ("tail", {"tail": "b", "a": "b", "b": "a"}, "a"),
        ("self", {"self": "self"}, "self"),
    ],
)
def test_resolve_root_id(
    session_id: str, parents: dict[str, str | None], expected: str
) -> None:
    """Gaps and cycles in parent links still resolve to one stable root."""
    assert resolve_root_id(session_id, parents) == expected, (
        "Root resolution must terminate on one retained session."
    )


@given(
    parents=st.dictionaries(
        st.sampled_from("abcdef"),
        st.none() | st.sampled_from("abcdefz"),
        min_size=1,
    ),
    data=st.data(),
)
def test_root_resolution_terminates_on_a_retained_session(
    parents: dict[str, str | None], data: st.DataObject
) -> None:
    """Any parent graph yields a retained root shared along the walk."""
    session_id = data.draw(st.sampled_from(sorted(parents)))
    root = resolve_root_id(session_id, parents)
    assert root in parents, "The root must be a retained session."
    assert resolve_root_id(root, parents) == root, "A root is its own root."


def test_feed_links_tabs_through_their_root_thread() -> None:
    """A child session exported in the feed opens as a tab of its root."""
    source = workspace_snapshot(session("root"), session("tab", parentSessionId="root"))
    links = {
        item.session_id: item.link
        for item in build_status_feed(source, RECENT_WRITE, options()).sessions
    }
    assert links == {
        "root": "https://lody.ai/leynos/sessions/root",
        "tab": "https://lody.ai/leynos/sessions/root?tab=session%3Atab",
    }, "Family members must share the root's web route."
